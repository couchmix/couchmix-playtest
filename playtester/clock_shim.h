/* Included only by pad_shim.c. The runner keeps a read-only shared clock
 * page in the game jail. Engines see elapsed play time. Drivers and the
 * compositor continue to use kernel time for device and IPC deadlines. */
#include <limits.h>
#include <link.h>
#include <linux/futex.h>
#include <semaphore.h>
#include <stddef.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/timerfd.h>
#include <time.h>

struct clock_page {
    uint64_t magic;
    uint32_t version, reserved;
    _Atomic uint64_t epoch;
    _Atomic int64_t mono, raw, boot;
};
_Static_assert(offsetof(struct clock_page, epoch) == 16 &&
               offsetof(struct clock_page, boot) == 40, "clock page ABI");
_Static_assert(ATOMIC_LLONG_LOCK_FREE == 2, "clock reads must be signal-safe");

static _Atomic(const struct clock_page *) page;
static atomic_int cond_clock_known;

/* No allocation, lazy binding or loader lock from clock_gettime. */
#define CLOCK_SYMBOLS(X) \
    X(syscall) X(clock_gettime) X(clock_nanosleep) X(nanosleep) \
    X(pthread_cond_signal) X(pthread_cond_broadcast) \
    X(pthread_cond_timedwait) X(pthread_cond_clockwait) X(sem_clockwait) \
    X(pthread_mutex_clocklock) X(pthread_rwlock_clockrdlock) X(pthread_rwlock_clockwrlock) \
    X(timerfd_create) X(timerfd_settime) X(read) X(write)
#define DECLARE(name) static _Atomic(__typeof__(&name)) real_##name;
CLOCK_SYMBOLS(DECLARE)
#undef DECLARE

/* glibc's condvar clock bit survives process sharing and address reuse.
 * Check the ABI on this libc before relying on it. */
static int check_cond_clock(void) {
    pthread_condattr_t attr;
    pthread_cond_t mono, wall = PTHREAD_COND_INITIALIZER;
    if (pthread_condattr_init(&attr)) return 0;
    int ok = 0;
    if (!pthread_condattr_setclock(&attr, CLOCK_MONOTONIC) && !pthread_cond_init(&mono, &attr)) {
        ok = (mono.__data.__wrefs & 2) && !(wall.__data.__wrefs & 2);
        pthread_cond_destroy(&mono);
    }
    pthread_condattr_destroy(&attr);
    return ok;
}

/* An earlier DSO constructor may use a pthread wait before this DSO's
 * constructor runs. Only those non-signal-safe waits need early resolution.
 * read, write, clocks, sleeps and timerfds have direct syscall fallbacks instead. */
static void resolve_clock_symbols(void) {
#define LOAD(name) real_##name = dlsym(RTLD_NEXT, #name);
    CLOCK_SYMBOLS(LOAD)
#undef LOAD
}

__attribute__((constructor))
static void init_clock(void) {
    resolve_clock_symbols();
    const char *path = getenv("PLAYTEST_CLOCK");
    if (!path || !*path) return;
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return;
    struct stat st;
    void *map = MAP_FAILED;
    if (!fstat(fd, &st) && st.st_size >= (off_t)sizeof(struct clock_page))
        map = mmap(NULL, sizeof(struct clock_page), PROT_READ, MAP_SHARED, fd, 0);
    close(fd);
    if (map == MAP_FAILED) return;
    const struct clock_page *p = map;
    if (p->magic != UINT64_C(0x5054434c4f434b31) || p->version != 1) {
        munmap(map, sizeof(*p));
        return;
    }
    cond_clock_known = check_cond_clock();
    atomic_store_explicit(&page, p, memory_order_release);
}

static int driver_call(void *caller) {
    struct dl_find_object obj;
    if (_dl_find_object(caller, &obj) || !obj.dlfo_link_map) return 0;
    const char *name = obj.dlfo_link_map->l_name;
    if (!name || !*name) return 0;
    const char *slash = strrchr(name, '/');
    if (slash) name = slash + 1;
    if (strncmp(name, "lib", 3)) return 0;
    static const char *const prefixes[] = {
        "vulkan_", "gallium", "mesa", "EGL", "GL", "drm", "pulse",
        "asound", "pipewire", "spa", "wayland", "dbus"
    };
    for (size_t i = 0; i < sizeof(prefixes) / sizeof(*prefixes); ++i)
        if (!strncmp(name + 3, prefixes[i], strlen(prefixes[i]))) return 1;
    return 0;
}
#define ENGINE_CALL (atomic_load_explicit(&page, memory_order_acquire) && \
                     !driver_call(__builtin_return_address(0)))

#define NS 1000000000LL
static int64_t ns(struct timespec t) {
    if (t.tv_sec < 0) return 0;
    if (t.tv_sec > (INT64_MAX - t.tv_nsec) / NS) return INT64_MAX;
    return t.tv_sec * NS + t.tv_nsec;
}

static struct timespec ts(int64_t n) {
    if (n < 0) n = 0;
    return (struct timespec){n / NS, n % NS};
}

static int valid_time(const struct timespec *t) {
    return t && t->tv_sec >= 0 && t->tv_nsec >= 0 && t->tv_nsec < NS;
}

static int64_t plus_ns(int64_t a, int64_t b) {
    return a > INT64_MAX - b ? INT64_MAX : a + b;
}

static uint64_t epoch(void) {
    return atomic_load_explicit(&page->epoch, memory_order_acquire);
}

/* Retry if the whole process was stopped between the clock read and the
 * offset read. An odd epoch means the writer is still publishing offsets. */
struct sample { uint64_t epoch; int64_t offset, now; };
static struct sample sample_time(clockid_t clock, int need_now) {
    const _Atomic int64_t *offset = clock == CLOCK_BOOTTIME ? &page->boot :
                                    clock == CLOCK_MONOTONIC_RAW ? &page->raw : &page->mono;
    struct sample s;
    do {
        do { s.epoch = epoch(); } while (s.epoch & 1);
        s.offset = atomic_load_explicit(offset, memory_order_acquire);
        s.now = 0;
        if (need_now) {
            struct timespec t;
            real_clock_gettime(clock, &t);
            s.now = ns(t) - s.offset;
            if (s.now < 0) s.now = 0;
        }
        atomic_thread_fence(memory_order_acquire);
    } while (s.epoch != epoch());
    return s;
}

int clock_gettime(clockid_t clock, struct timespec *out) {
    if (!real_clock_gettime) return syscall(SYS_clock_gettime, clock, out);
    if ((clock != CLOCK_MONOTONIC && clock != CLOCK_MONOTONIC_RAW &&
         clock != CLOCK_MONOTONIC_COARSE && clock != CLOCK_BOOTTIME) || !ENGINE_CALL)
        return real_clock_gettime(clock, out);
    if (clock == CLOCK_MONOTONIC_COARSE) clock = CLOCK_MONOTONIC;
    *out = ts(sample_time(clock, 1).now);
    return 0;
}

/* An absolute sleep can be restarted without adding time for each pause.
 * Use libc's cancellable wait, including for originally relative sleeps. */
static int sleep_until(clockid_t clock, int absolute, const struct timespec *req,
                       struct timespec *remaining) {
    struct sample s = sample_time(clock, !absolute);
    int64_t deadline = plus_ns(s.now, ns(*req));
    for (;;) {
        struct timespec target = ts(plus_ns(deadline, s.offset));
        int rc = real_clock_nanosleep(clock, TIMER_ABSTIME, &target, NULL);
        if (rc == EINTR && remaining && !absolute)
            *remaining = ts(deadline - sample_time(clock, 1).now);
        if (rc || epoch() == s.epoch) return rc;
        s = sample_time(clock, 0);
    }
}

int clock_nanosleep(clockid_t clock, int flags, const struct timespec *req,
                    struct timespec *remaining) {
    if (!real_clock_nanosleep)
        return syscall(SYS_clock_nanosleep, clock, flags, req, remaining) ? errno : 0;
    if ((clock == CLOCK_MONOTONIC || clock == CLOCK_BOOTTIME ||
         (clock == CLOCK_REALTIME && flags == 0)) &&
        !(flags & ~TIMER_ABSTIME) && ENGINE_CALL && valid_time(req))
        return sleep_until(clock == CLOCK_REALTIME ? CLOCK_MONOTONIC : clock,
                           flags & TIMER_ABSTIME, req, remaining);
    return real_clock_nanosleep(clock, flags, req, remaining);
}

int nanosleep(const struct timespec *req, struct timespec *remaining) {
    if (!real_nanosleep) return syscall(SYS_nanosleep, req, remaining);
    if (!ENGINE_CALL || !valid_time(req)) return real_nanosleep(req, remaining);
    int rc = sleep_until(CLOCK_MONOTONIC, 0, req, remaining);
    if (!rc) return 0;
    errno = rc;
    return -1;
}

/* The kernel can time out a waiter during a pause. A signal delivered
 * before that waiter reacquires its mutex would then be lost on retry.
 * Keep bounded, process-local sequence numbers. A hash collision can only
 * produce a permitted spurious wake that rechecks the caller's predicate. */
static _Atomic uint64_t *wake_counter(pthread_cond_t *cond) {
    static _Atomic uint64_t signals[2048];
    uintptr_t addr = (uintptr_t)cond;
    return cond ? &signals[((addr >> 3) ^ (addr >> 12)) % 2048] : NULL;
}

static void note_wake(pthread_cond_t *cond) {
    if (page && cond) atomic_fetch_add(wake_counter(cond), 1);
}

int pthread_cond_signal(pthread_cond_t *cond) {
    if (!real_pthread_cond_signal) resolve_clock_symbols();
    note_wake(cond);
    return real_pthread_cond_signal(cond);
}

int pthread_cond_broadcast(pthread_cond_t *cond) {
    if (!real_pthread_cond_broadcast) resolve_clock_symbols();
    note_wake(cond);
    return real_pthread_cond_broadcast(cond);
}

/* Only timeouts may be retried; a real wake, a cancellation, or a signal
 * must reach the caller. pthread APIs return errors, sem_clockwait sets errno. */
#define WAIT_UNTIL(active, cond, call, timed_out) do {                           \
    int shifted = (active) && ENGINE_CALL && valid_time(deadline);               \
    /* One snapshot for the whole wait, including any retries. */                  \
    _Atomic uint64_t *wakes = shifted ? wake_counter(cond) : NULL;                \
    uint64_t before = wakes ? atomic_load(wakes) : 0;                             \
    for (;;) {                                                                   \
        struct sample s = {0};                                                   \
        struct timespec host;                                                    \
        const struct timespec *target = deadline;                                \
        if (shifted) {                                                           \
            s = sample_time(CLOCK_MONOTONIC, 0);                                 \
            host = ts(plus_ns(ns(*deadline), s.offset));                         \
            target = &host;                                                      \
        }                                                                        \
        int rc = (call);                                                         \
        if (!shifted || !(timed_out) || epoch() == s.epoch) return rc;           \
        if (wakes && atomic_load(wakes) != before) return 0;                      \
    }                                                                            \
} while (0)

int pthread_cond_timedwait(pthread_cond_t *cond, pthread_mutex_t *lock,
                           const struct timespec *deadline) {
    if (!real_pthread_cond_timedwait) resolve_clock_symbols();
    int mono = cond_clock_known && (__atomic_load_n(&cond->__data.__wrefs, __ATOMIC_RELAXED) & 2);
    WAIT_UNTIL(mono, cond, real_pthread_cond_timedwait(cond, lock, target), rc == ETIMEDOUT);
}

int pthread_cond_clockwait(pthread_cond_t *cond, pthread_mutex_t *lock, clockid_t clock,
                           const struct timespec *deadline) {
    if (!real_pthread_cond_clockwait) resolve_clock_symbols();
    WAIT_UNTIL(clock == CLOCK_MONOTONIC, cond, real_pthread_cond_clockwait(cond, lock, clock, target),
               rc == ETIMEDOUT);
}

int sem_clockwait(sem_t *sem, clockid_t clock, const struct timespec *deadline) {
    if (!real_sem_clockwait) resolve_clock_symbols();
    WAIT_UNTIL(clock == CLOCK_MONOTONIC, NULL, real_sem_clockwait(sem, clock, target),
               rc < 0 && errno == ETIMEDOUT);
}

int pthread_mutex_clocklock(pthread_mutex_t *lock, clockid_t clock, const struct timespec *deadline) {
    if (!real_pthread_mutex_clocklock) resolve_clock_symbols();
    WAIT_UNTIL(clock == CLOCK_MONOTONIC, NULL, real_pthread_mutex_clocklock(lock, clock, target),
               rc == ETIMEDOUT);
}

int pthread_rwlock_clockrdlock(pthread_rwlock_t *lock, clockid_t clock, const struct timespec *deadline) {
    if (!real_pthread_rwlock_clockrdlock) resolve_clock_symbols();
    WAIT_UNTIL(clock == CLOCK_MONOTONIC, NULL, real_pthread_rwlock_clockrdlock(lock, clock, target),
               rc == ETIMEDOUT);
}

int pthread_rwlock_clockwrlock(pthread_rwlock_t *lock, clockid_t clock, const struct timespec *deadline) {
    if (!real_pthread_rwlock_clockwrlock) resolve_clock_symbols();
    WAIT_UNTIL(clock == CLOCK_MONOTONIC, NULL, real_pthread_rwlock_clockwrlock(lock, clock, target),
               rc == ETIMEDOUT);
}
#undef WAIT_UNTIL

/* The number of variadic arguments to syscall is unknown. Forward
 * non-futex calls with their original registers and stack (important for
 * clone and for calls with no arguments). Before constructors run, use
 * Linux's syscall ABI directly, including for clock_gettime above. */
#define STR_IMPL(x) #x
#define STR(x) STR_IMPL(x)
__attribute__((used)) static long boot_error(long result) {
    errno = -result;
    return -1;
}

__asm__(".pushsection .text\n"
        ".global syscall\n"
        ".type syscall, %function\n"
        "syscall:\n"
#if defined(__x86_64__)
        "endbr64\n"
        "mov real_syscall(%rip), %r11\n"
        "test %r11, %r11\n"
        "jz 1f\n"
        "cmp $" STR(SYS_futex) ", %rdi\n"
        "je engine_futex\n"
        "jmp *%r11\n"
        "1: mov %rdi, %rax\n"
        "mov %rsi, %rdi\n"
        "mov %rdx, %rsi\n"
        "mov %rcx, %rdx\n"
        "mov %r8, %r10\n"
        "mov %r9, %r8\n"
        "mov 8(%rsp), %r9\n"
        "syscall\n"
        "cmp $-4095, %rax\n"
        "jb 2f\n"
        "mov %rax, %rdi\n"
        "jmp boot_error\n"
#elif defined(__aarch64__)
        "hint #34\n" /* bti c */
        "adrp x9, real_syscall\n"
        "ldr x9, [x9, :lo12:real_syscall]\n"
        "cbz x9, 1f\n"
        "cmp x0, #" STR(SYS_futex) "\n"
        "b.eq engine_futex\n"
        "br x9\n"
        "1: mov x8, x0\n"
        "mov x0, x1\n"
        "mov x1, x2\n"
        "mov x2, x3\n"
        "mov x3, x4\n"
        "mov x4, x5\n"
        "mov x5, x6\n"
        "svc #0\n"
        "cmn x0, #4095\n"
        "b.cs boot_error\n"
#else
#error "The playtest clock requires the Linux amd64 or arm64 syscall ABI"
#endif
        "2: ret\n"
        ".size syscall, .-syscall\n"
        ".popsection\n");

__attribute__((used))
static long engine_futex(long nr, void *addr, int op, int value,
                         const struct timespec *timeout, void *addr2, int mask) {
    /* FUTEX_LOCK_PI always takes a realtime deadline on Linux. The
     * monotonic variant is FUTEX_LOCK_PI2 without FUTEX_CLOCK_REALTIME.
     * Other operations can pass integers in the timeout argument. */
    int cmd = op & FUTEX_CMD_MASK;
    if ((op & FUTEX_CLOCK_REALTIME) ||
        (cmd != FUTEX_WAIT && cmd != FUTEX_WAIT_BITSET &&
         cmd != FUTEX_WAIT_REQUEUE_PI && cmd != FUTEX_LOCK_PI2) ||
        !timeout || !ENGINE_CALL || !valid_time(timeout))
        return real_syscall(nr, addr, op, value, timeout, addr2, mask);
    int relative = cmd == FUTEX_WAIT;
    struct sample s = sample_time(CLOCK_MONOTONIC, relative);
    int64_t deadline = plus_ns(ns(*timeout), s.now);
    for (;;) {
        struct timespec host = ts(relative ? deadline - s.now : plus_ns(deadline, s.offset));
        long rc = real_syscall(nr, addr, op, value, &host, addr2, mask);
        if (rc != -1 || errno != ETIMEDOUT || epoch() == s.epoch) return rc;
        s = sample_time(CLOCK_MONOTONIC, relative);
    }
}

/* dup aliases share the timer and its next virtual expiration. A bounded
 * table keeps read/close allocation-free, including in signal handlers. */
struct play_timer {
    atomic_int refs;
    _Atomic uint64_t generation;
    clockid_t clock;
    uint64_t created, epoch;
    int64_t next, interval;
};
static struct play_timer timers[MAX_TRACKED_FD];
static _Atomic(struct play_timer *) timer_fds[MAX_TRACKED_FD];

static struct play_timer *fd_timer(int fd) {
    return (unsigned)fd < MAX_TRACKED_FD ? atomic_load(&timer_fds[fd]) : NULL;
}

static void set_timer(int fd, struct play_timer *timer) {
    if ((unsigned)fd >= MAX_TRACKED_FD) return;
    if (timer) atomic_fetch_add(&timer->refs, 1);
    struct play_timer *old = atomic_exchange(&timer_fds[fd], timer);
    if (old) atomic_fetch_sub(&old->refs, 1);
}

/* An odd generation reserves the slot only while programming the timer.
 * Never hold it over a cancellable read. Advancing the generation prevents a
 * delayed reader from overwriting a concurrent rearm or a reused descriptor. */
static void lock_timer(struct play_timer *t) {
    uint64_t gen;
    do {
        gen = atomic_load(&t->generation);
    } while ((gen & 1) || !atomic_compare_exchange_weak(&t->generation, &gen, gen + 1));
}

static void unlock_timer(struct play_timer *t) {
    atomic_fetch_add(&t->generation, 1);
}

int timerfd_create(clockid_t clock, int flags) {
    if (!real_timerfd_create) return syscall(SYS_timerfd_create, clock, flags);
    int fd = real_timerfd_create(clock, flags);
    if ((unsigned)fd >= MAX_TRACKED_FD) return fd;
    mark_fd(fd, 0);
    if ((clock != CLOCK_MONOTONIC && clock != CLOCK_BOOTTIME) || !ENGINE_CALL) return fd;
    for (unsigned i = 0; i < MAX_TRACKED_FD; i++) {
        struct play_timer *t = &timers[i];
        int expected = 0;
        if (!atomic_compare_exchange_strong(&t->refs, &expected, 1)) continue;
        lock_timer(t);
        t->created = atomic_load(&t->generation);
        t->clock = clock;
        t->next = 0;
        t->interval = 0;
        t->epoch = epoch();
        atomic_store(&timer_fds[fd], t);
        unlock_timer(t);
        break;
    }
    return fd;
}

int timerfd_settime(int fd, int flags, const struct itimerspec *value, struct itimerspec *old) {
    if (!real_timerfd_settime) return syscall(SYS_timerfd_settime, fd, flags, value, old);
    struct play_timer *t = fd_timer(fd);
    if (!t || !value || !valid_time(&value->it_value) || !valid_time(&value->it_interval))
        return real_timerfd_settime(fd, flags, value, old);
    lock_timer(t);
    if (fd_timer(fd) != t) {
        unlock_timer(t);
        return real_timerfd_settime(fd, flags, value, old);
    }
    struct sample s = sample_time(t->clock, 1);
    struct itimerspec host = *value;
    int64_t next = ns(value->it_value);
    if (next && (flags & TFD_TIMER_ABSTIME))
        host.it_value = ts(plus_ns(next, s.offset));
    else if (next)
        next = plus_ns(s.now, next);
    int rc = real_timerfd_settime(fd, flags, &host, old);
    if (!rc) {
        t->next = next;
        t->interval = ns(host.it_interval);
        t->epoch = s.epoch;
    }
    unlock_timer(t);
    return rc;
}

ssize_t read(int fd, void *buf, size_t size) {
    if (!real_read) return syscall(SYS_read, fd, buf, size);
    struct play_timer *t = fd_timer(fd);
    if (!t) return real_read(fd, buf, size);
    for (;;) {
        uint64_t before = atomic_load(&t->generation);
        ssize_t n = real_read(fd, buf, size);
        if (n != sizeof(uint64_t)) return n;
        /* Another thread may have armed this very timer while we slept.
         * Take a fresh reservation, but never touch a recycled slot or
         * replace a newer arm that already uses the current clock epoch. */
        uint64_t gen = atomic_load(&t->generation);
        if ((gen & 1) || !atomic_compare_exchange_strong(&t->generation, &gen, gen + 1))
            return n;
        if (fd_timer(fd) != t || t->created > before || !t->next) {
            unlock_timer(t);
            return n;
        }
        int64_t next = t->next, period = t->interval;
        struct sample s = sample_time(t->clock, 1);
        uint64_t ticks;
        memcpy(&ticks, buf, sizeof(ticks));
        int paused = s.epoch != t->epoch;
        if (!paused && gen != before && s.now < next) {
            unlock_timer(t);
            return n;
        }
        if (paused) {
            /* The kernel counted expirations during SIGSTOP. Restore the
             * original phase, including a one-shot that fired too early. */
            ticks = s.now < next ? 0 : period ? 1 + (s.now - next) / period : 1;
        }
        if (ticks) {
            if (!period) next = 0;
            else if (ticks > (uint64_t)((INT64_MAX - next) / period)) next = INT64_MAX;
            else next += ticks * period;
        }
        t->next = next;
        if (!paused) {
            unlock_timer(t);
            return n;
        }
        struct itimerspec host = {
            .it_interval = ts(period),
            .it_value = ts(next ? plus_ns(next, s.offset) : 0),
        };
        int rc = real_timerfd_settime(fd, TFD_TIMER_ABSTIME, &host, NULL);
        if (!rc) t->epoch = s.epoch;
        unlock_timer(t);
        if (rc) return -1;
        if (ticks) {
            memcpy(buf, &ticks, sizeof(ticks));
            return n;
        }
    }
}
