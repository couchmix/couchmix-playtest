/* Minimal process-local evdev preload for Couchmix's virtual P1 pad.
 *
 * Intercepts only /dev/input/event0 inside the game's Couchmix jail so any
 * Linux engine (native or couchmix-web) receives real evdev packets emitted
 * by couchmix-input without requiring root or host /dev/uinput, and without
 * touching /sys, /dev/dri, Vulkan, or any other file descriptor.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/un.h>
#include <unistd.h>

#define MAX_TRACKED_FD 8192
#define PAD_PATH "/dev/input/event0"

static atomic_uchar tracked[MAX_TRACKED_FD];

struct pad_meta {
    uint32_t minor;
    uint16_t bustype;
    uint16_t vendor;
    uint16_t product;
    uint16_t version;
    char name[128];
    char phys[128];
    uint8_t ev_bits[8];
    uint8_t key_bits[96];
    uint8_t abs_bits[8];
    struct input_absinfo abs[ABS_CNT];
};

static struct pad_meta meta;
static pthread_once_t meta_once = PTHREAD_ONCE_INIT;
static bool meta_ready = false;

static void init_meta(void) {
    const char *path = getenv("PLAYTEST_PAD_META");
    if (!path || !*path) return;
    int (*real_open)(const char *, int, ...) = dlsym(RTLD_NEXT, "open");
    if (!real_open) return;
    int fd = real_open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return;
    size_t got = 0;
    uint8_t *dst = (uint8_t *)&meta;
    while (got < sizeof(meta)) {
        ssize_t n = read(fd, dst + got, sizeof(meta) - got);
        if (n <= 0) break;
        got += (size_t)n;
    }
    int (*real_close)(int) = dlsym(RTLD_NEXT, "close");
    if (real_close) real_close(fd);
    if (got == sizeof(meta)) meta_ready = true;
}

static void load_meta(void) {
    pthread_once(&meta_once, init_meta);
}

static bool is_pad_path(const char *path) {
    if (!path) return false;
    return strcmp(path, PAD_PATH) == 0 || strcmp(path, "/dev/input//event0") == 0;
}

static bool is_tracked(int fd) {
    return fd >= 0 && fd < MAX_TRACKED_FD && atomic_load_explicit(&tracked[fd], memory_order_relaxed) != 0;
}

static void mark_fd(int fd, unsigned char val) {
    if (fd >= 0 && fd < MAX_TRACKED_FD) {
        atomic_store_explicit(&tracked[fd], val, memory_order_relaxed);
    }
}

static unsigned int pad_minor(void) {
    load_meta();
    return meta_ready && meta.minor ? meta.minor : 255u;
}

static int connect_pad(int flags) {
    load_meta();
    const char *sock_path = getenv("PLAYTEST_PAD_SOCK");
    if (!sock_path || !*sock_path) {
        errno = ENOENT;
        return -1;
    }
    int stype = SOCK_STREAM;
    if (flags & O_NONBLOCK) stype |= SOCK_NONBLOCK;
    if (flags & O_CLOEXEC) stype |= SOCK_CLOEXEC;
    int fd = socket(AF_UNIX, stype, 0);
    if (fd < 0) return -1;
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(sock_path) >= sizeof(addr.sun_path)) {
        int (*real_close)(int) = dlsym(RTLD_NEXT, "close");
        if (real_close) real_close(fd);
        errno = ENAMETOOLONG;
        return -1;
    }
    strcpy(addr.sun_path, sock_path);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0 && errno != EINPROGRESS) {
        int saved = errno;
        int (*real_close)(int) = dlsym(RTLD_NEXT, "close");
        if (real_close) real_close(fd);
        errno = saved;
        return -1;
    }
    mark_fd(fd, 1);
    return fd;
}

static void fake_stat(struct stat *st) {
    st->st_mode = S_IFCHR | 0660;
    st->st_rdev = makedev(13, pad_minor());
    st->st_size = 0;
}

int open(const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, mode_t);
        va_end(ap);
    }
    if (is_pad_path(path)) return connect_pad(flags);
    static int (*real_open)(const char *, int, ...) = NULL;
    if (!real_open) real_open = dlsym(RTLD_NEXT, "open");
    int fd = real_open(path, flags, mode);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

int open64(const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, mode_t);
        va_end(ap);
    }
    if (is_pad_path(path)) return connect_pad(flags);
    static int (*real_open64)(const char *, int, ...) = NULL;
    if (!real_open64) real_open64 = dlsym(RTLD_NEXT, "open64");
    int fd = real_open64(path, flags, mode);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

int openat(int dirfd, const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, mode_t);
        va_end(ap);
    }
    if (is_pad_path(path)) return connect_pad(flags);
    static int (*real_openat)(int, const char *, int, ...) = NULL;
    if (!real_openat) real_openat = dlsym(RTLD_NEXT, "openat");
    int fd = real_openat(dirfd, path, flags, mode);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

int openat64(int dirfd, const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, mode_t);
        va_end(ap);
    }
    if (is_pad_path(path)) return connect_pad(flags);
    static int (*real_openat64)(int, const char *, int, ...) = NULL;
    if (!real_openat64) real_openat64 = dlsym(RTLD_NEXT, "openat64");
    int fd = real_openat64(dirfd, path, flags, mode);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

int __open_2(const char *path, int flags) {
    if (is_pad_path(path)) return connect_pad(flags);
    static int (*real_fn)(const char *, int) = NULL;
    if (!real_fn) real_fn = dlsym(RTLD_NEXT, "__open_2");
    int fd = real_fn(path, flags);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

int __openat_2(int dirfd, const char *path, int flags) {
    if (is_pad_path(path)) return connect_pad(flags);
    static int (*real_fn)(int, const char *, int) = NULL;
    if (!real_fn) real_fn = dlsym(RTLD_NEXT, "__openat_2");
    int fd = real_fn(dirfd, path, flags);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

int close(int fd) {
    mark_fd(fd, 0);
    static int (*real_close)(int) = NULL;
    if (!real_close) real_close = dlsym(RTLD_NEXT, "close");
    return real_close(fd);
}

int dup(int oldfd) {
    static int (*real_dup)(int) = NULL;
    if (!real_dup) real_dup = dlsym(RTLD_NEXT, "dup");
    int n = real_dup(oldfd);
    if (n >= 0) mark_fd(n, is_tracked(oldfd) ? 1 : 0);
    return n;
}

int dup2(int oldfd, int newfd) {
    static int (*real_dup2)(int, int) = NULL;
    if (!real_dup2) real_dup2 = dlsym(RTLD_NEXT, "dup2");
    int n = real_dup2(oldfd, newfd);
    if (n >= 0) mark_fd(n, is_tracked(oldfd) ? 1 : 0);
    return n;
}

int dup3(int oldfd, int newfd, int flags) {
    static int (*real_dup3)(int, int, int) = NULL;
    if (!real_dup3) real_dup3 = dlsym(RTLD_NEXT, "dup3");
    int n = real_dup3(oldfd, newfd, flags);
    if (n >= 0) mark_fd(n, is_tracked(oldfd) ? 1 : 0);
    return n;
}

int fcntl(int fd, int cmd, ...) {
    va_list ap;
    va_start(ap, cmd);
    unsigned long arg = va_arg(ap, unsigned long);
    va_end(ap);
    static int (*real_fcntl)(int, int, ...) = NULL;
    if (!real_fcntl) real_fcntl = dlsym(RTLD_NEXT, "fcntl");
    int r = real_fcntl(fd, cmd, arg);
    if (r >= 0 && (cmd == F_DUPFD || cmd == F_DUPFD_CLOEXEC)) {
        mark_fd(r, is_tracked(fd) ? 1 : 0);
    }
    return r;
}

int access(const char *path, int mode) {
    if (is_pad_path(path)) return 0;
    static int (*real_access)(const char *, int) = NULL;
    if (!real_access) real_access = dlsym(RTLD_NEXT, "access");
    return real_access(path, mode);
}

int faccessat(int dirfd, const char *path, int mode, int flags) {
    if (is_pad_path(path)) return 0;
    static int (*real_faccessat)(int, const char *, int, int) = NULL;
    if (!real_faccessat) real_faccessat = dlsym(RTLD_NEXT, "faccessat");
    return real_faccessat(dirfd, path, mode, flags);
}

int stat(const char *path, struct stat *st) {
    static int (*real_stat)(const char *, struct stat *) = NULL;
    if (!real_stat) real_stat = dlsym(RTLD_NEXT, "stat");
    int r = real_stat(path, st);
    if (r == 0 && is_pad_path(path)) fake_stat(st);
    return r;
}

int lstat(const char *path, struct stat *st) {
    static int (*real_lstat)(const char *, struct stat *) = NULL;
    if (!real_lstat) real_lstat = dlsym(RTLD_NEXT, "lstat");
    int r = real_lstat(path, st);
    if (r == 0 && is_pad_path(path)) fake_stat(st);
    return r;
}

int fstat(int fd, struct stat *st) {
    static int (*real_fstat)(int, struct stat *) = NULL;
    if (!real_fstat) real_fstat = dlsym(RTLD_NEXT, "fstat");
    int r = real_fstat(fd, st);
    if (r == 0 && is_tracked(fd)) fake_stat(st);
    return r;
}

int fstatat(int dirfd, const char *path, struct stat *st, int flags) {
    static int (*real_fstatat)(int, const char *, struct stat *, int) = NULL;
    if (!real_fstatat) real_fstatat = dlsym(RTLD_NEXT, "fstatat");
    int r = real_fstatat(dirfd, path, st, flags);
    if (r == 0 && is_pad_path(path)) fake_stat(st);
    return r;
}

int statx(int dirfd, const char *path, int flags, unsigned int mask, struct statx *stx) {
    static int (*real_statx)(int, const char *, int, unsigned int, struct statx *) = NULL;
    if (!real_statx) real_statx = dlsym(RTLD_NEXT, "statx");
    int r = real_statx(dirfd, path, flags, mask, stx);
    if (r == 0 && is_pad_path(path)) {
        stx->stx_mode = S_IFCHR | 0660;
        stx->stx_rdev_major = 13;
        stx->stx_rdev_minor = pad_minor();
        stx->stx_size = 0;
    }
    return r;
}

static int copy_bytes(void *dst, size_t dst_len, const void *src, size_t src_len) {
    size_t n = dst_len < src_len ? dst_len : src_len;
    memset(dst, 0, dst_len);
    memcpy(dst, src, n);
    return (int)n;
}

int ioctl(int fd, unsigned long req, ...) {
    va_list ap;
    va_start(ap, req);
    void *arg = va_arg(ap, void *);
    va_end(ap);
    if (!is_tracked(fd)) {
        static int (*real_ioctl)(int, unsigned long, ...) = NULL;
        if (!real_ioctl) real_ioctl = dlsym(RTLD_NEXT, "ioctl");
        return real_ioctl(fd, req, arg);
    }
    load_meta();
    if (!meta_ready) {
        errno = ENODEV;
        return -1;
    }
    unsigned int type = _IOC_TYPE(req);
    unsigned int nr = _IOC_NR(req);
    unsigned int size = _IOC_SIZE(req);
    if (type != 'E') {
        errno = ENOTTY;
        return -1;
    }
    if (req == EVIOCGVERSION) {
        *(int *)arg = EV_VERSION;
        return 0;
    }
    if (req == EVIOCGID) {
        struct input_id id = {meta.bustype, meta.vendor, meta.product, meta.version};
        memcpy(arg, &id, sizeof(id));
        return 0;
    }
    if (nr == 0x06) { /* EVIOCGNAME */
        return copy_bytes(arg, size, meta.name, strnlen(meta.name, sizeof(meta.name) - 1) + 1);
    }
    if (nr == 0x07) { /* EVIOCGPHYS */
        return copy_bytes(arg, size, meta.phys, strnlen(meta.phys, sizeof(meta.phys) - 1) + 1);
    }
    if (nr == 0x08) { /* EVIOCGUNIQ */
        return copy_bytes(arg, size, "", 1);
    }
    if (nr == 0x09 || (nr >= 0x18 && nr <= 0x1b)) { /* EVIOCGPROP/KEY/LED/SND/SW */
        memset(arg, 0, size);
        return (int)size;
    }
    if (nr >= 0x20 && nr < 0x20 + EV_MAX) { /* EVIOCGBIT(ev) */
        unsigned int ev = nr - 0x20;
        if (ev == 0) return copy_bytes(arg, size, meta.ev_bits, sizeof(meta.ev_bits));
        if (ev == EV_KEY) return copy_bytes(arg, size, meta.key_bits, sizeof(meta.key_bits));
        if (ev == EV_ABS) return copy_bytes(arg, size, meta.abs_bits, sizeof(meta.abs_bits));
        memset(arg, 0, size);
        return (int)size;
    }
    if (nr >= 0x40 && nr < 0x40 + ABS_CNT) { /* EVIOCGABS(code) */
        unsigned int code = nr - 0x40;
        size_t n = size < sizeof(struct input_absinfo) ? size : sizeof(struct input_absinfo);
        memcpy(arg, &meta.abs[code], n);
        return 0;
    }
    if (nr == 0x84) { /* EVIOCGEFFECTS */
        *(int *)arg = 0;
        return 0;
    }
    if (nr == 0x90 || nr == 0xa0) { /* EVIOCGRAB / EVIOCSCLOCKID */
        return 0;
    }
    errno = ENOTTY;
    return -1;
}
