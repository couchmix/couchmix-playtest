/* A real evdev client in the same preload and device namespace as a game. */
#define _GNU_SOURCE
#ifdef CHECK_SIGNAL_SAFETY
/* Linked only into the test build of the shim. Link wrapping makes lazy
 * symbol resolution or a mutex anywhere in the write path a test failure. */
#include <pthread.h>
#include <signal.h>
#include <unistd.h>

extern volatile sig_atomic_t in_write;
void *__real_dlsym(void *, const char *);
int __real_pthread_mutex_lock(pthread_mutex_t *);

void *__wrap_dlsym(void *handle, const char *symbol) {
    if (in_write) _exit(91);
    return __real_dlsym(handle, symbol);
}

int __wrap_pthread_mutex_lock(pthread_mutex_t *lock) {
    if (in_write) _exit(92);
    return __real_pthread_mutex_lock(lock);
}

#else
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

volatile sig_atomic_t in_write;
static int fd;
static volatile sig_atomic_t signals;

static void issue(unsigned short code, int value) {
    struct input_event event = {.type = EV_FF, .code = code, .value = value};
    in_write = 1;
    errno = EDOM;
    assert(write(fd, &event, sizeof(event)) == sizeof(event));
    assert(errno == EDOM);
    in_write = 0;
}

static void handler(int sig) {
    (void)sig;
    issue(0, 1);
    signals++;
}

static void upload(struct ff_effect *effect, int id, int strong, int weak, int length) {
    *effect = (struct ff_effect){.type = FF_RUMBLE, .id = id, .replay.length = length,
              .u.rumble = {.strong_magnitude = strong, .weak_magnitude = weak}};
    assert(ioctl(fd, EVIOCSFF, effect) == 0);
    assert(effect->id >= 0 && effect->id < 16);
}

static void close_cycles(void) {
    /* Keep a separate open and its effect alive across every cycle. A
     * device-wide reset would free slot 0. No cleanup would exhaust slot 1. */
    int probe = fd;
    struct ff_effect eff;
    issue(0, 0);  /* A stop with no prior upload is harmless. */
    upload(&eff, -1, 4, 5, 0);
    assert(eff.id == 0);
    for (int i = 0; i < 20; i++) {
        fd = open("/dev/input/event0", O_RDWR | O_NONBLOCK);
        assert(fd >= 0);
        upload(&eff, -1, 6, 7, 0);
        assert(eff.id == 1);
        assert(ioctl(probe, EVIOCSFF, &eff) < 0);
        assert(ioctl(probe, EVIOCRMFF, 1) < 0);
        int alias = dup(fd);
        int other = fcntl(fd, i % 2 ? F_DUPFD : F_DUPFD_CLOEXEC, 0);
        assert(alias >= 0 && other >= 0);
        assert(close(fd) == 0);
        fd = alias;
        assert(dup2(fd, fd) == fd);
        assert(dup3(fd, other, O_CLOEXEC) == other);
        assert(close(other) == 0);
        issue(1, 1);  /* Still live on the last alias, until close or dup2. */
        if (i % 2) assert(dup2(probe, fd) == fd);
        assert(close(fd) == 0);
    }
    fd = probe;
    upload(&eff, 0, 12, 13, 0);
    assert(ioctl(fd, EVIOCRMFF, 0) == 0);
    issue(0, 0);
    assert(close(fd) == 0);
}

int main(int argc, char **argv) {
    assert(argc == 2);
    fd = open("/dev/input/event0", O_RDWR | O_NONBLOCK);
    assert(fd >= 0);
    unsigned char types[8], effects[16];
    int slots = -1;
    assert(ioctl(fd, EVIOCGBIT(0, sizeof(types)), types) > 0);
    assert(ioctl(fd, EVIOCGBIT(EV_FF, sizeof(effects)), effects) >= 11);
    assert(ioctl(fd, EVIOCGEFFECTS, &slots) == 0);
    int enabled = strcmp(argv[1], "off") != 0;
    assert(slots == (enabled ? 16 : 0));
    assert(!!(types[EV_FF / 8] & (1 << (EV_FF % 8))) == enabled);
    assert(!!(effects[FF_RUMBLE / 8] & (1 << (FF_RUMBLE % 8))) == enabled);
    assert(!!(effects[FF_GAIN / 8] & (1 << (FF_GAIN % 8))) == enabled);
    struct ff_effect eff = {.type = FF_RUMBLE, .id = -1};
    if (!enabled) {
        assert(ioctl(fd, EVIOCSFF, &eff) < 0);
        return 0;
    }

    if (!strcmp(argv[1], "close")) {
        close_cycles();
        return 0;
    }
    upload(&eff, -1, 65535, 32768, 0);
    assert(eff.id == 0);
    if (!strcmp(argv[1], "pressure")) {
        int size = 4096;
        assert(setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof(size)) == 0);
        assert(signal(SIGUSR1, handler) != SIG_ERR);
        for (int i = 0; i < 1000; ++i) raise(SIGUSR1);
        assert(signals == 1000);
        for (int i = 0; i < 99000; ++i) issue(0, 1);
        /* No final successful send or atexit: terminal drops must be visible. */
        _exit(0);
    }

    issue(FF_GAIN, 65535);
    issue(0, 1);
    usleep(10000);
    issue(0, 0);
    issue(0, 1);
    usleep(10000);
    upload(&eff, 0, 0, 0, 0);
    upload(&eff, 0, 20, 10, 25);
    issue(0, 1);
    usleep(50000);
    upload(&eff, 0, 20, 10, 0);
    issue(0, 1);
    issue(FF_GAIN, 0);
    issue(FF_GAIN, 65535);
    issue(0, 1);
    assert(ioctl(fd, EVIOCRMFF, 0) == 0);
    assert(ioctl(fd, EVIOCRMFF, 0) < 0);
    for (int id = 0; id < 16; ++id) {
        upload(&eff, -1, 3, 2, 1);
        assert(eff.id == id);
    }
    eff.id = -1;
    assert(ioctl(fd, EVIOCSFF, &eff) < 0 && errno == ENOSPC);
    eff.id = 16;
    assert(ioctl(fd, EVIOCSFF, &eff) < 0 && errno == EINVAL);
    eff.type = FF_SINE;
    eff.id = 0;
    assert(ioctl(fd, EVIOCSFF, &eff) < 0 && errno == EINVAL);
    in_write = 1;
    assert(write(STDOUT_FILENO, "ok\n", 3) == 3);
    return 0;
}
#endif
