/* Process-local evdev and optional virtual-time preload for Couchmix.
 *
 * Pad emulation intercepts only configured /dev/input/eventN inside the game's Couchmix jail so any
 * Linux engine (native or couchmix-web) receives real evdev packets emitted
 * by couchmix-input without requiring root or host /dev/uinput, and without
 * touching /sys, /dev/dri, or Vulkan. clock_shim.h handles play time.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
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
#define MAX_PADS 4

static void mark_fd(int fd, unsigned file);
#include "clock_shim.h"

/* An open file description is shared by dup aliases. Pack its index and pad
 * into the high 16 bits of each effect, leaving 48 for length and magnitudes.
 * An ordinary descriptor and an empty effect both use owner zero. */
#define PAD_BITS 3
#define PAD_NUMBER(file) ((file) & ((1u << PAD_BITS) - 1))
#define FF_SLOTS 16
_Static_assert(MAX_TRACKED_FD <= (1u << (16 - PAD_BITS)) &&
               MAX_PADS < (1u << PAD_BITS), "FF owner must fit in 16 bits");
static atomic_uint tracked[MAX_TRACKED_FD], file_refs[MAX_TRACKED_FD];
static _Atomic uint64_t effects[MAX_PADS][FF_SLOTS];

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
    uint8_t ff_bits[16];
    uint32_t max_effects;
};

_Static_assert(sizeof(struct pad_meta) == 1936, "pad_host metadata ABI");
_Static_assert(ATOMIC_CHAR_LOCK_FREE == 2 && ATOMIC_POINTER_LOCK_FREE == 2 &&
               ATOMIC_INT_LOCK_FREE == 2 && ATOMIC_LONG_LOCK_FREE == 2 &&
               ATOMIC_LLONG_LOCK_FREE == 2, "write must be signal-safe");

static struct pad_meta metas[MAX_PADS];
static pthread_once_t meta_once = PTHREAD_ONCE_INIT;
static unsigned pad_count;
static const char *pad_dir;

static void init_meta(void) {
    pad_dir = getenv("PLAYTEST_PAD_DIR");
    if (!pad_dir || !*pad_dir) return;
    const char *count = getenv("PLAYTEST_PAD_COUNT");
    if (count && (count[0] < '1' || count[0] > '0' + MAX_PADS || count[1])) return;
    pad_count = count ? (unsigned)(count[0] - '0') : 1;
    int (*real_open)(const char *, int, ...) = dlsym(RTLD_NEXT, "open");
    int (*real_close)(int) = dlsym(RTLD_NEXT, "close");
    if (!real_open || !real_close) return;
    for (unsigned slot = 0; slot < pad_count; ++slot) {
        char path[sizeof(((struct sockaddr_un *)0)->sun_path)];
        int len = snprintf(path, sizeof(path), "%s/pad%u.meta", pad_dir, slot);
        if (len < 0 || (size_t)len >= sizeof(path)) continue;
        int fd = real_open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        struct pad_meta meta;
        size_t got = 0;
        while (got < sizeof(meta)) {
            ssize_t n = read(fd, (uint8_t *)&meta + got, sizeof(meta) - got);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) break;
            got += (size_t)n;
        }
        real_close(fd);
        if (got == sizeof(meta)) metas[slot] = meta;
    }
}

static unsigned fd_file(int fd) {
    if (fd < 0 || fd >= MAX_TRACKED_FD) return 0;
    return atomic_load(&tracked[fd]);
}

static unsigned char fd_pad(int fd) {
    return PAD_NUMBER(fd_file(fd));
}

/* A dirfd may come from opendir, duplication or inheritance. Check its
 * identity only for candidate event names, without depending on /proc. */
static int input_dir(int dirfd) {
    struct stat input, base;
    int saved = errno;
    int match = stat("/dev/input", &input) == 0 &&
                (dirfd == AT_FDCWD ? stat(".", &base) : fstat(dirfd, &base)) == 0 &&
                input.st_dev == base.st_dev && input.st_ino == base.st_ino;
    errno = saved;
    return match;
}

static unsigned char at_pad(int dirfd, const char *path, int flags) {
    if (!path || !*path) return (flags & AT_EMPTY_PATH) ? fd_pad(dirfd) : 0;
    int relative = *path != '/';
    if (!relative) {
        const char prefix[] = "/dev/input/";
        if (strncmp(path, prefix, sizeof(prefix) - 1) != 0) return 0;
        path += sizeof(prefix) - 1;
    }
    while (*path == '/' || (path[0] == '.' && path[1] == '/'))
        path += *path == '/' ? 1 : 2;
    if (strncmp(path, "event", 5) || path[5] < '0' || path[5] >= '0' + MAX_PADS || path[6])
        return 0;
    if (relative && !input_dir(dirfd)) return 0;
    pthread_once(&meta_once, init_meta);
    unsigned slot = (unsigned)(path[5] - '0');
    return slot < pad_count ? slot + 1 : 0;
}

static unsigned char path_pad(const char *path) {
    return at_pad(AT_FDCWD, path, 0);
}

static int erase_effect(unsigned slot, unsigned id, unsigned file) {
    _Atomic uint64_t *dst = &effects[slot][id];
    uint64_t prev = atomic_load(dst);
    do {
        if ((prev >> 48) != file) return 0;
    } while (!atomic_compare_exchange_strong(dst, &prev, 0));
    return 1;
}

/* refs == 0 is free, 1 is reserved while flushing, and each open alias
 * contributes one more. Don't recycle an owner until its effects are gone. */
static unsigned new_file(unsigned pad) {
    for (unsigned i = 0; i < MAX_TRACKED_FD; i++) {
        unsigned free = 0;
        if (atomic_compare_exchange_strong(&file_refs[i], &free, 2))
            return (i << PAD_BITS) | pad;
    }
    return 0;
}

static void mark_fd(int fd, unsigned file) {
    if ((unsigned)fd >= MAX_TRACKED_FD) return;
    unsigned old = atomic_exchange(&tracked[fd], file);
    if (old && atomic_fetch_sub(&file_refs[old >> PAD_BITS], 1) == 2) {
        for (unsigned i = 0; i < FF_SLOTS; i++)
            erase_effect(PAD_NUMBER(old) - 1, i, old);
        atomic_store(&file_refs[old >> PAD_BITS], 0);
    }
    if (fd_timer(fd)) set_timer(fd, NULL);
}

static void copy_fd(int dst, int src) {
    if (dst < 0 || dst == src || dst >= MAX_TRACKED_FD) return;
    unsigned file = fd_file(src);
    if (file) atomic_fetch_add(&file_refs[file >> PAD_BITS], 1);
    mark_fd(dst, file); /* dup2/3 implicitly close the old destination. */
    set_timer(dst, fd_timer(src));
}

/* Fixed-size little-endian frames on the evdev socket's reverse channel.
 * The shim only records requests. No physical motors are touched. */
enum ff_op {FF_COUNTER, FF_UPLOAD, FF_PLAY, FF_ERASE, FF_SET_GAIN};
struct ff_frame {
    uint32_t magic, dropped;
    uint64_t time_ns;
    uint16_t op, id, strong, weak, length, reserved;
    int32_t value;
};
_Static_assert(sizeof(struct ff_frame) == 32, "pad_host feedback ABI");
#define FF_MAGIC UINT32_C(0x31464650)
static _Atomic(_Atomic uint64_t *) drop_counter[MAX_PADS];
static atomic_uint pending_drops[MAX_PADS];

/* A full socket may stay full right up to exit. Share a size-sealed counter
 * once per process and pad so the host still sees even the last dropped event.
 * No new writable mount in the jail. Fall back to piggybacking on later events. */
static void share_counter(int fd, unsigned slot) {
    if (atomic_load(&drop_counter[slot])) return;
    int counter = memfd_create("playtest-ff", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (counter < 0) return;
    size_t n = sizeof(uint64_t);
    if (ftruncate(counter, n) || fcntl(counter, F_ADD_SEALS,
                                     F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL)) goto out;
    _Atomic uint64_t *ptr = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_SHARED, counter, 0);
    if (ptr == MAP_FAILED) goto out;
    struct ff_frame init = {.magic=FF_MAGIC, .op=FF_COUNTER};
    struct iovec data = {&init, sizeof(init)};
    union {struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))];} anc = {0};
    struct msghdr msg = {.msg_iov=&data, .msg_iovlen=1, .msg_control=anc.bytes,
                         .msg_controllen=sizeof(anc.bytes)};
    struct cmsghdr *h = CMSG_FIRSTHDR(&msg);
    h->cmsg_level = SOL_SOCKET;
    h->cmsg_type = SCM_RIGHTS;
    h->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(h), &counter, sizeof(counter));
    _Atomic uint64_t *empty = NULL;
    if (sendmsg(fd, &msg, MSG_NOSIGNAL | MSG_DONTWAIT) != sizeof(init) ||
        !atomic_compare_exchange_strong(&drop_counter[slot], &empty, ptr))
        munmap(ptr, n);
out:
    close(counter);
}

static void ff_send(int fd, unsigned slot, uint16_t op, uint16_t id,
                    uint64_t effect, int32_t value) {
    int saved = errno;
    struct timespec now = {0};
    syscall(SYS_clock_gettime, CLOCK_MONOTONIC, &now);
    uint32_t lost = atomic_exchange_explicit(&pending_drops[slot], 0, memory_order_relaxed);
    struct ff_frame event = {
        .magic = FF_MAGIC, .dropped = lost, .time_ns = ns(now), .op = op, .id = id,
        .strong = (uint16_t)effect, .weak = (uint16_t)(effect >> 16),
        .length = (uint16_t)(effect >> 32), .value = value,
    };
    if (send(fd, &event, sizeof(event), MSG_DONTWAIT | MSG_NOSIGNAL) != sizeof(event)) {
        _Atomic uint64_t *counter = atomic_load(&drop_counter[slot]);
        if (counter) atomic_fetch_add_explicit(counter, 1u + lost, memory_order_relaxed);
        else atomic_fetch_add_explicit(&pending_drops[slot], 1u + lost, memory_order_relaxed);
    }
    errno = saved;
}

static int ff_upload(int fd, unsigned file, struct ff_effect *eff) {
    unsigned slot = PAD_NUMBER(file) - 1;
    if (!eff || eff->type != FF_RUMBLE || eff->id < -1 || eff->id >= FF_SLOTS) {
        errno = EINVAL;
        return -1;
    }
    uint64_t value = ((uint64_t)file << 48) | eff->u.rumble.strong_magnitude |
                     ((uint64_t)eff->u.rumble.weak_magnitude << 16) |
                     ((uint64_t)eff->replay.length << 32);
    if (eff->id == -1) {
        for (int i = 0; i < FF_SLOTS; ++i) {
            uint64_t empty = 0;
            if (atomic_compare_exchange_strong(&effects[slot][i], &empty, value)) {
                eff->id = i;
                break;
            }
        }
        if (eff->id == -1) {errno = ENOSPC; return -1;}
    } else {
        _Atomic uint64_t *dst = &effects[slot][eff->id];
        uint64_t prev = atomic_load(dst);
        do {
            if ((prev >> 48) != file) {errno = EINVAL; return -1;}
        } while (!atomic_compare_exchange_strong(dst, &prev, value));
    }
    ff_send(fd, slot, FF_UPLOAD, eff->id, value, 0);
    return 0;
}

/* This path is also used by async signal handlers and earlier DSO constructors.
 * Do not resolve symbols, allocate, or take locks here or in ff_send. */
ssize_t write(int fd, const void *buf, size_t size) {
    unsigned file = fd_file(fd);
    unsigned pad = PAD_NUMBER(file);
    if (!pad) {
        if (!real_write) return syscall(SYS_write, fd, buf, size);
        return real_write(fd, buf, size);
    }
    unsigned slot = pad - 1;
    if (!size) return 0;
    if (!buf || size % sizeof(struct input_event)) {errno = EINVAL; return -1;}
    for (size_t off = 0; off < size; off += sizeof(struct input_event)) {
        struct input_event ev;
        memcpy(&ev, (const uint8_t *)buf + off, sizeof(ev));
        if (ev.type != EV_FF) continue;
        if (!metas[slot].max_effects || ev.value < 0) {errno = EINVAL; return -1;}
        if (ev.code == FF_GAIN) {
            if (ev.value > 65535) {errno = EINVAL; return -1;}
            ff_send(fd, slot, FF_SET_GAIN, ev.code, 0, ev.value);
            continue;
        }
        if (ev.code >= FF_SLOTS) {errno = EINVAL; return -1;}
        uint64_t effect = atomic_load(&effects[slot][ev.code]);
        if ((effect >> 48) != file) {
            /* Some clients send a redundant stop after erasure or on a
             * fresh descriptor. It cannot stop a different client's effect. */
            if (!ev.value) continue;
            errno = EINVAL;
            return -1;
        }
        ff_send(fd, slot, FF_PLAY, ev.code, effect, ev.value);
    }
    return (ssize_t)size;
}

static int connect_pad(unsigned char pad, int flags) {
    if (!metas[pad - 1].minor) {
        errno = ENODEV;
        return -1;
    }
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    int len = snprintf(addr.sun_path, sizeof(addr.sun_path), "%s/evdev%u.sock", pad_dir, pad - 1u);
    if (len < 0 || (size_t)len >= sizeof(addr.sun_path)) {
        errno = ENAMETOOLONG;
        return -1;
    }
    int stype = SOCK_STREAM;
    if (flags & O_NONBLOCK) stype |= SOCK_NONBLOCK;
    if (flags & O_CLOEXEC) stype |= SOCK_CLOEXEC;
    int fd = socket(AF_UNIX, stype, 0);
    if (fd < 0) return -1;
    if (fd >= MAX_TRACKED_FD || connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        int saved = fd >= MAX_TRACKED_FD ? EMFILE : errno;
        close(fd);
        errno = saved;
        return -1;
    }
    unsigned file = new_file(pad);
    if (!file) {
        close(fd);
        errno = EMFILE;
        return -1;
    }
    mark_fd(fd, file);
    if (metas[pad - 1].max_effects) share_counter(fd, pad - 1);
    return fd;
}

int open(const char *path, int flags, ...) {
    mode_t mode = 0;
    if ((flags & O_CREAT) || (flags & O_TMPFILE) == O_TMPFILE) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, mode_t);
        va_end(ap);
    }
    unsigned char pad = path_pad(path);
    if (pad) return connect_pad(pad, flags);
    static int (*real_open)(const char *, int, ...) = NULL;
    if (!real_open) real_open = dlsym(RTLD_NEXT, "open");
    int fd = real_open(path, flags, mode);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

int open64(const char *path, int flags, ...) {
    mode_t mode = 0;
    if ((flags & O_CREAT) || (flags & O_TMPFILE) == O_TMPFILE) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, mode_t);
        va_end(ap);
    }
    unsigned char pad = path_pad(path);
    if (pad) return connect_pad(pad, flags);
    static int (*real_open64)(const char *, int, ...) = NULL;
    if (!real_open64) real_open64 = dlsym(RTLD_NEXT, "open64");
    int fd = real_open64(path, flags, mode);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

int openat(int dirfd, const char *path, int flags, ...) {
    mode_t mode = 0;
    if ((flags & O_CREAT) || (flags & O_TMPFILE) == O_TMPFILE) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, mode_t);
        va_end(ap);
    }
    unsigned char pad = at_pad(dirfd, path, 0);
    if (pad) return connect_pad(pad, flags);
    static int (*real_openat)(int, const char *, int, ...) = NULL;
    if (!real_openat) real_openat = dlsym(RTLD_NEXT, "openat");
    int fd = real_openat(dirfd, path, flags, mode);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

int openat64(int dirfd, const char *path, int flags, ...) {
    mode_t mode = 0;
    if ((flags & O_CREAT) || (flags & O_TMPFILE) == O_TMPFILE) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, mode_t);
        va_end(ap);
    }
    unsigned char pad = at_pad(dirfd, path, 0);
    if (pad) return connect_pad(pad, flags);
    static int (*real_openat64)(int, const char *, int, ...) = NULL;
    if (!real_openat64) real_openat64 = dlsym(RTLD_NEXT, "openat64");
    int fd = real_openat64(dirfd, path, flags, mode);
    if (fd >= 0) mark_fd(fd, 0);
    return fd;
}

/* glibc's fortified open variants omit the mode argument. */
#define WRAP_OPEN2(name, params, args, dir)                             \
    int name params {                                                   \
        unsigned char pad = at_pad(dir, path, 0);                       \
        if (pad) return connect_pad(pad, flags);                        \
        static __typeof__(&name) real;                                  \
        if (!real) real = dlsym(RTLD_NEXT, #name);                      \
        int fd = real args;                                             \
        if (fd >= 0) mark_fd(fd, 0);                                   \
        return fd;                                                      \
    }

WRAP_OPEN2(__open_2, (const char *path, int flags), (path, flags), AT_FDCWD)
WRAP_OPEN2(__open64_2, (const char *path, int flags), (path, flags), AT_FDCWD)
WRAP_OPEN2(__openat_2, (int dirfd, const char *path, int flags), (dirfd, path, flags), dirfd)
WRAP_OPEN2(__openat64_2, (int dirfd, const char *path, int flags), (dirfd, path, flags), dirfd)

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
    copy_fd(n, oldfd);
    return n;
}

int dup2(int oldfd, int newfd) {
    static int (*real_dup2)(int, int) = NULL;
    if (!real_dup2) real_dup2 = dlsym(RTLD_NEXT, "dup2");
    int n = real_dup2(oldfd, newfd);
    copy_fd(n, oldfd);
    return n;
}

int dup3(int oldfd, int newfd, int flags) {
    static int (*real_dup3)(int, int, int) = NULL;
    if (!real_dup3) real_dup3 = dlsym(RTLD_NEXT, "dup3");
    int n = real_dup3(oldfd, newfd, flags);
    copy_fd(n, oldfd);
    return n;
}

static int pad_fcntl(int (*real)(int, int, ...), int fd, int cmd, va_list ap) {
    int result;
    switch (cmd) {
    case F_GETFD: case F_GETFL: case F_GETOWN: case F_GETSIG:
    case F_GETLEASE: case F_GETPIPE_SZ: case F_GET_SEALS:
        return real(fd, cmd);
    case F_DUPFD: case F_DUPFD_CLOEXEC:
        result = real(fd, cmd, va_arg(ap, int));
        copy_fd(result, fd);
        return result;
    case F_SETFD: case F_SETFL: case F_SETOWN: case F_SETSIG:
    case F_SETLEASE: case F_SETPIPE_SZ: case F_ADD_SEALS: case F_NOTIFY:
        return real(fd, cmd, va_arg(ap, int));
    default:
        return real(fd, cmd, va_arg(ap, void *));
    }
}

#define WRAP_FCNTL(name)                                                \
    int name(int fd, int cmd, ...) {                                    \
        static __typeof__(&name) real;                                  \
        if (!real) real = dlsym(RTLD_NEXT, #name);                      \
        va_list ap;                                                     \
        va_start(ap, cmd);                                              \
        int result = pad_fcntl(real, fd, cmd, ap);                      \
        va_end(ap);                                                     \
        return result;                                                  \
    }

WRAP_FCNTL(fcntl)
WRAP_FCNTL(fcntl64)

int access(const char *path, int mode) {
    if (path_pad(path)) return 0;
    static int (*real_access)(const char *, int) = NULL;
    if (!real_access) real_access = dlsym(RTLD_NEXT, "access");
    return real_access(path, mode);
}

int faccessat(int dirfd, const char *path, int mode, int flags) {
    if (at_pad(dirfd, path, flags)) return 0;
    static int (*real_faccessat)(int, const char *, int, int) = NULL;
    if (!real_faccessat) real_faccessat = dlsym(RTLD_NEXT, "faccessat");
    return real_faccessat(dirfd, path, mode, flags);
}

/* Godot and SDL use both ABIs. Preserve the real placeholder's metadata,
 * replacing just the character-device identity used to deduplicate pads. */
#define WRAP_STAT(name, params, args, owner)                            \
    int name params {                                                   \
        static __typeof__(&name) real;                                  \
        if (!real) real = dlsym(RTLD_NEXT, #name);                      \
        int result = real args;                                         \
        if (result != 0) return result;                                 \
        unsigned char pad = (owner);                                    \
        if (pad && metas[pad - 1].minor) {                              \
            st->st_mode = S_IFCHR | 0660;                               \
            st->st_rdev = makedev(13, metas[pad - 1].minor);            \
            st->st_size = 0;                                            \
        }                                                               \
        return 0;                                                       \
    }

#define WRAP_STAT_ABI(suffix, type)                                                  \
    WRAP_STAT(stat##suffix, (const char *path, type *st), (path, st), path_pad(path)) \
    WRAP_STAT(lstat##suffix, (const char *path, type *st), (path, st), path_pad(path)) \
    WRAP_STAT(fstat##suffix, (int fd, type *st), (fd, st), fd_pad(fd))                \
    WRAP_STAT(fstatat##suffix, (int dirfd, const char *path, type *st, int flags),    \
              (dirfd, path, st, flags), at_pad(dirfd, path, flags))                   \
    WRAP_STAT(__xstat##suffix, (int v, const char *path, type *st),                   \
              (v, path, st), path_pad(path))                                          \
    WRAP_STAT(__lxstat##suffix, (int v, const char *path, type *st),                  \
              (v, path, st), path_pad(path))                                          \
    WRAP_STAT(__fxstat##suffix, (int v, int fd, type *st), (v, fd, st), fd_pad(fd))   \
    WRAP_STAT(__fxstatat##suffix, (int v, int dirfd, const char *path, type *st, int flags), \
              (v, dirfd, path, st, flags), at_pad(dirfd, path, flags))

WRAP_STAT_ABI(, struct stat)
WRAP_STAT_ABI(64, struct stat64)

int statx(int dirfd, const char *path, int flags, unsigned int mask, struct statx *stx) {
    static int (*real_statx)(int, const char *, int, unsigned int, struct statx *) = NULL;
    if (!real_statx) real_statx = dlsym(RTLD_NEXT, "statx");
    int r = real_statx(dirfd, path, flags, mask, stx);
    unsigned char pad = at_pad(dirfd, path, flags);
    if (r == 0 && pad && metas[pad - 1].minor) {
        stx->stx_mode = S_IFCHR | 0660;
        stx->stx_rdev_major = 13;
        stx->stx_rdev_minor = metas[pad - 1].minor;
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
    /* EVIOCRMFF is an integer effect ID, even though the request uses _IOW. */
    void *arg = req == EVIOCRMFF ? (void *)(intptr_t)va_arg(ap, int) : va_arg(ap, void *);
    va_end(ap);
    unsigned file = fd_file(fd);
    unsigned pad = PAD_NUMBER(file);
    if (!pad) {
        static int (*real_ioctl)(int, unsigned long, ...) = NULL;
        if (!real_ioctl) real_ioctl = dlsym(RTLD_NEXT, "ioctl");
        return real_ioctl(fd, req, arg);
    }
    const struct pad_meta *meta = &metas[pad - 1];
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
        struct input_id id = {meta->bustype, meta->vendor, meta->product, meta->version};
        memcpy(arg, &id, sizeof(id));
        return 0;
    }
    if (nr == 0x06) { /* EVIOCGNAME */
        return copy_bytes(arg, size, meta->name, strnlen(meta->name, sizeof(meta->name) - 1) + 1);
    }
    if (nr == 0x07) { /* EVIOCGPHYS */
        return copy_bytes(arg, size, meta->phys, strnlen(meta->phys, sizeof(meta->phys) - 1) + 1);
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
        if (ev == 0) return copy_bytes(arg, size, meta->ev_bits, sizeof(meta->ev_bits));
        if (ev == EV_FF) return copy_bytes(arg, size, meta->ff_bits, sizeof(meta->ff_bits));
        if (ev == EV_KEY) return copy_bytes(arg, size, meta->key_bits, sizeof(meta->key_bits));
        if (ev == EV_ABS) return copy_bytes(arg, size, meta->abs_bits, sizeof(meta->abs_bits));
        memset(arg, 0, size);
        return (int)size;
    }
    if (nr >= 0x40 && nr < 0x40 + ABS_CNT) { /* EVIOCGABS(code) */
        unsigned int code = nr - 0x40;
        size_t n = size < sizeof(struct input_absinfo) ? size : sizeof(struct input_absinfo);
        memcpy(arg, &meta->abs[code], n);
        return 0;
    }
    if (req == EVIOCGEFFECTS) {
        *(int *)arg = meta->max_effects;
        return 0;
    }
    if (meta->max_effects && req == EVIOCSFF) return ff_upload(fd, file, arg);
    if (meta->max_effects && req == EVIOCRMFF) {
        int id = (int)(intptr_t)arg;
        if (id < 0 || id >= FF_SLOTS || !erase_effect(pad - 1, id, file)) {
            errno = EINVAL;
            return -1;
        }
        ff_send(fd, pad - 1, FF_ERASE, id, 0, 0);
        return 0;
    }
    if (nr == 0x90 || nr == 0xa0) { /* EVIOCGRAB / EVIOCSCLOCKID */
        return 0;
    }
    errno = ENOTTY;
    return -1;
}
