/* Exercise the same glibc/evdev interfaces as a jailed game. Also build with
 * -D_FILE_OFFSET_BITS=64: that is how Godot reaches the separate *64 symbols. */
#define _GNU_SOURCE
#include <assert.h>
#include <fcntl.h>
#include <linux/input.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <unistd.h>

#ifdef __USE_FILE_OFFSET64
#define __xstat __xstat64
#define __lxstat __lxstat64
#define __fxstat __fxstat64
#define __fxstatat __fxstatat64
#define __openat_2 __openat64_2
#endif
extern int __openat_2(int, const char *, int);
extern int __xstat(int, const char *, struct stat *);
extern int __lxstat(int, const char *, struct stat *);
extern int __fxstat(int, int, struct stat *);
extern int __fxstatat(int, int, const char *, struct stat *, int);

static int pads[4];
static dev_t devices[4];
static const int keys[4] = {BTN_A, BTN_B, BTN_X, BTN_Y};

static void identity(int slot, int fd) {
    char phys[128], expected[128];
    struct stat st;
    snprintf(expected, sizeof(expected), "couchmix/pad%d", slot);
    assert(fstat(fd, &st) == 0 && st.st_rdev == devices[slot] && S_ISCHR(st.st_mode));
    assert(ioctl(fd, EVIOCGPHYS(sizeof(phys)), phys) > 0 && !strcmp(phys, expected));
}

static void relative_discovery(int slot) {
    char name[32];
    snprintf(name, sizeof(name), "event%d", slot);
    int dir = open("/dev/input", O_PATH | O_DIRECTORY | O_CLOEXEC);
    assert(dir >= 0);
    struct stat st;
    struct statx sx;
    assert(faccessat(dir, name, R_OK, 0) == 0);
    assert(fstatat(dir, name, &st, AT_SYMLINK_NOFOLLOW) == 0);
    assert(S_ISCHR(st.st_mode) && st.st_rdev == devices[slot]);
    assert(__fxstatat(0, dir, name, &st, 0) == 0 && st.st_rdev == devices[slot]);
    assert(statx(dir, name, 0, STATX_BASIC_STATS, &sx) == 0);
    assert(sx.stx_rdev_major == 13 && sx.stx_rdev_minor == minor(devices[slot]));
    int fd = openat(dir, name, O_RDONLY | O_CLOEXEC);
    assert(fd >= 0);
    identity(slot, fd);
    close(fd);
    fd = __openat_2(dir, name, O_RDONLY);
    assert(fd >= 0);
    identity(slot, fd);
    close(fd);
    assert(fchdir(dir) == 0);
    assert(stat(name, &st) == 0 && st.st_rdev == devices[slot]);
    fd = open(name, O_RDONLY);
    assert(fd >= 0);
    identity(slot, fd);
    close(fd);
    assert(chdir("/") == 0);
    close(dir);

    /* A game asset called event0 must remain an ordinary file. */
    dir = open("/other", O_RDONLY | O_DIRECTORY);
    assert(dir >= 0);
    assert(fstatat(dir, "event0", &st, 0) == 0 && S_ISREG(st.st_mode));
    fd = openat(dir, "event0", O_RDONLY);
    assert(fd >= 0 && fstat(fd, &st) == 0 && S_ISREG(st.st_mode));
    close(fd);
    close(dir);
}

static void discover(int slot) {
    struct stat st;
    struct statx sx;
    char path[64];
    snprintf(path, sizeof(path), slot % 2 ? "/dev/input//event%d" : "/dev/input/event%d", slot);
    assert(access(path, R_OK) == 0 && stat(path, &st) == 0 && S_ISCHR(st.st_mode));
    dev_t dev = devices[slot] = st.st_rdev;
    assert(major(dev) == 13 && minor(dev) >= 192 && minor(dev) <= 255);
    for (int j = 0; j < slot; ++j) assert(dev != devices[j]);
    int fd = pads[slot] = slot % 2 ? openat(AT_FDCWD, path, O_RDONLY) : open(path, O_RDONLY);
    assert(fd >= 0);
    identity(slot, fd);
    assert(lstat(path, &st) == 0 && st.st_rdev == dev);
    assert(fstatat(AT_FDCWD, path, &st, 0) == 0 && st.st_rdev == dev);
    assert(fstatat(fd, "", &st, AT_EMPTY_PATH) == 0 && st.st_rdev == dev);
    assert(statx(AT_FDCWD, path, 0, STATX_BASIC_STATS, &sx) == 0);
    assert(sx.stx_rdev_major == 13 && sx.stx_rdev_minor == minor(dev));
    assert(__xstat(0, path, &st) == 0 && st.st_rdev == dev);
    assert(__lxstat(0, path, &st) == 0 && st.st_rdev == dev);
    assert(__fxstat(0, fd, &st) == 0 && st.st_rdev == dev);
    assert(__fxstatat(0, AT_FDCWD, path, &st, 0) == 0 && st.st_rdev == dev);
    int copy = dup(fd);
    identity(slot, copy);
    identity(0, dup2(pads[0], copy));
    identity(slot, dup3(fd, copy, O_CLOEXEC));
    assert(fcntl(copy, F_GETFD) & FD_CLOEXEC);
    close(copy);
    copy = fcntl(fd, F_DUPFD_CLOEXEC, 0);
    identity(slot, copy);
    close(copy);
    copy = fcntl(fd, F_DUPFD, 0);
    identity(slot, copy);
    close(copy);
}

static void report(int slot, int axes, int pressed) {
    struct input_event ev;
    int bits = 0;
    for (;;) {
        assert(read(pads[slot], &ev, sizeof(ev)) == sizeof(ev));
        if (ev.type == EV_SYN && ev.code == SYN_REPORT) break;
        if (axes) {
            assert(ev.type == EV_ABS && ev.code <= ABS_RZ && ev.value == pressed * 655);
            bits |= 1 << ev.code;
        } else {
            assert(ev.type == EV_KEY && ev.code == keys[slot] && ev.value == pressed);
            bits++;
        }
    }
    assert(bits == (axes ? 63 : 1));
}

int main(int argc, char **argv) {
    assert(argc == 3);
    int count = atoi(argv[1]), repeats = atoi(argv[2]);
    assert(count >= 1 && count <= 4);
    assert(access("/dev/input/host-marker", F_OK) < 0);
    if (count < 4) assert(access("/dev/input/event3", F_OK) < 0);
    for (int i = 0; i < count; ++i) discover(i);
    for (int i = 0; i < count; ++i) relative_discovery(i);
    assert(access("/dev/input/event4", F_OK) < 0);
    if (!repeats) return 0; /* Discovery probe closes before a single report. */
    puts("READY");
    fflush(stdout);
    for (int frame = 0; frame < 2; ++frame)
        for (int i = 0; i < count; ++i) report(i, 1, frame == 0);
    /* Deliberately stop consuming P4 after the first press and release. */
    for (int frame = 0; frame < repeats; ++frame)
        for (int i = 0; i < count && (i < 3 || frame < 2); ++i)
            report(i, 0, frame % 2 == 0);
    puts("DONE");
    fflush(stdout);
    return getchar() != EOF;
}
