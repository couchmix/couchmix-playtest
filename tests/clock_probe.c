/* Run as an ordinary dynamically linked client, and build the driver call
 * separately so the preload must distinguish callers in the same process. */
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/futex.h>
#include <pthread.h>
#include <semaphore.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <sys/timerfd.h>
#include <time.h>
#include <unistd.h>

static int64_t now(clockid_t id) {
    struct timespec t;
    assert(!clock_gettime(id, &t));
    assert(t.tv_sec >= 0 && t.tv_nsec >= 0 && t.tv_nsec < 1000000000);
    return t.tv_sec * INT64_C(1000000000) + t.tv_nsec;
}

#ifndef DRIVER
static void check_oneshot(int fd) {
    struct itimerspec once = {.it_value = {0, 500000}};
    uint64_t ticks;
    assert(!timerfd_settime(fd, 0, &once, NULL));
    assert(read(fd, &ticks, sizeof(ticks)) == sizeof(ticks) && ticks == 1);
    assert(!close(fd));
}
#endif

#ifdef EARLY
/* glibc initializes this second preload before the shim. The shared page
 * already has an offset, so the raw kernel clock distinguishes this path. */
__attribute__((constructor)) static void early(void) {
    struct timespec raw;
    assert(!syscall(SYS_clock_gettime, CLOCK_MONOTONIC, &raw));
    assert(now(CLOCK_MONOTONIC) >= raw.tv_sec * INT64_C(1000000000) + raw.tv_nsec);
    assert(syscall(SYS_getpid) == getpid());
    assert(syscall(-1) == -1 && errno == ENOSYS);
    assert(!nanosleep(&(struct timespec){0, 500000}, NULL));
    check_oneshot(timerfd_create(CLOCK_MONOTONIC, TFD_CLOEXEC));
    pthread_cond_t cond = PTHREAD_COND_INITIALIZER;
    pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    assert(!pthread_mutex_lock(&lock));
    assert(pthread_cond_timedwait(&cond, &lock, &(struct timespec){0}) == ETIMEDOUT);
    assert(!pthread_mutex_unlock(&lock));
    puts("early ok");
}
#elif defined(DRIVER)
int64_t driver_now(void) { return now(CLOCK_MONOTONIC); }

void driver_wait(void) {
    struct timespec end;
    assert(!clock_gettime(CLOCK_MONOTONIC, &end));
    end.tv_sec += 2;
    assert(!clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &end, NULL));
}
#else
extern int64_t driver_now(void);
extern void driver_wait(void);

static pthread_barrier_t ready;
static atomic_int done;

static void *spin(void *arg) {
    clockid_t id = *(clockid_t *)arg;
    int64_t start = now(id), last = start;
    long backward = 0, samples = 0;
    pthread_barrier_wait(&ready);
    do {
        int64_t current = now(id);
        if (current < last) ++backward;
        last = current;
        ++samples;
    } while (!atomic_load(&done));
    printf("clock %d %ld %ld %.6f\n", id, backward, samples, (last - start) / 1e9);
    return NULL;
}

static void readers(void) {
    clockid_t ids[] = {CLOCK_MONOTONIC, CLOCK_MONOTONIC_RAW, CLOCK_MONOTONIC_COARSE,
                       CLOCK_BOOTTIME};
    pthread_t threads[4];
    assert(!pthread_barrier_init(&ready, NULL, 5));
    for (int i = 0; i < 4; ++i)
        assert(!pthread_create(&threads[i], NULL, spin, &ids[i]));
    pthread_barrier_wait(&ready);
    int64_t wall = driver_now();
    puts("READY");
    assert(getchar() != EOF);
    atomic_store(&done, 1);
    printf("driver %.6f\n", (driver_now() - wall) / 1e9);
    for (int i = 0; i < 4; ++i) assert(!pthread_join(threads[i], NULL));
}

static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_rwlock_t rwlock = PTHREAD_RWLOCK_INITIALIZER;
static sem_t sem;
static uint32_t pi;

static void *waiter(void *arg) {
    const char *name = arg;
    pthread_cond_t cond;
    pthread_condattr_t attr;
    pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    clockid_t clock = !strcmp(name, "realtime") ? CLOCK_REALTIME : CLOCK_MONOTONIC;
    assert(!pthread_condattr_init(&attr));
    if (!strcmp(name, "cond"))
        assert(!pthread_condattr_setclock(&attr, CLOCK_MONOTONIC));
    assert(!pthread_cond_init(&cond, &attr));
    assert(!pthread_condattr_destroy(&attr));
    assert(!pthread_mutex_lock(&lock));
    pthread_barrier_wait(&ready);

    int64_t start = now(CLOCK_MONOTONIC);
    struct timespec end, duration = {2, 0};
    assert(!clock_gettime(clock, &end));
    end.tv_sec += 2;
    if (!strcmp(name, "driver")) {
        driver_wait();
    } else if (!strcmp(name, "nanosleep")) {
        assert(!nanosleep(&duration, NULL));
    } else if (!strcmp(name, "relative")) {
        assert(!clock_nanosleep(clock, 0, &duration, NULL));
    } else if (!strcmp(name, "absolute")) {
        assert(!clock_nanosleep(clock, TIMER_ABSTIME, &end, NULL));
    } else if (!strcmp(name, "cond") || !strcmp(name, "realtime")) {
        assert(pthread_cond_timedwait(&cond, &lock, &end) == ETIMEDOUT);
    } else if (!strcmp(name, "explicit")) {
        assert(pthread_cond_clockwait(&cond, &lock, clock, &end) == ETIMEDOUT);
    } else if (!strcmp(name, "sem")) {
        assert(sem_clockwait(&sem, clock, &end) == -1 && errno == ETIMEDOUT);
    } else if (!strcmp(name, "mutex")) {
        assert(pthread_mutex_clocklock(&mutex, clock, &end) == ETIMEDOUT);
    } else if (!strcmp(name, "readlock")) {
        assert(pthread_rwlock_clockrdlock(&rwlock, clock, &end) == ETIMEDOUT);
    } else if (!strcmp(name, "writelock")) {
        assert(pthread_rwlock_clockwrlock(&rwlock, clock, &end) == ETIMEDOUT);
    } else if (!strcmp(name, "pi2")) {
        assert(syscall(SYS_futex, &pi, FUTEX_LOCK_PI2_PRIVATE, 0, &end, NULL, 0) == -1
               && errno == ETIMEDOUT);
    } else if (!strcmp(name, "futex_relative")) {
        uint32_t value = 0;
        assert(syscall(SYS_futex, &value, FUTEX_WAIT_PRIVATE, 0, &duration, NULL, 0) == -1
               && errno == ETIMEDOUT);
    } else {
        assert(!strcmp(name, "futex"));
        uint32_t value = 0;
        assert(syscall(SYS_futex, &value, FUTEX_WAIT_BITSET_PRIVATE, 0, &end, NULL,
                       FUTEX_BITSET_MATCH_ANY) == -1 && errno == ETIMEDOUT);
    }
    printf("%s %.6f\n", name, (now(CLOCK_MONOTONIC) - start) / 1e9);
    assert(!pthread_mutex_unlock(&lock));
    assert(!pthread_cond_destroy(&cond));
    return NULL;
}

static int tick_timer(void) {
    int fd = timerfd_create(CLOCK_MONOTONIC, 0);
    struct itimerspec ticks = {{0, 16666667}, {0, 16666667}};
    assert(fd >= 0 && !timerfd_settime(fd, 0, &ticks, NULL));
    int alias = dup(fd);
    assert(alias >= 0);
    assert(dup2(alias, fd) == fd);
    assert(dup3(fd, alias, O_CLOEXEC) == alias);
    close(fd);
    fd = fcntl(alias, F_DUPFD, 0);
    assert(fd >= 0);
    close(alias);
    alias = fcntl(fd, F_DUPFD_CLOEXEC, 0);
    assert(alias >= 0);
    close(fd);
    return alias;
}

static void *blocked_reader(void *arg) {
    int fd = *(int *)arg;
    uint64_t ticks;
    pthread_barrier_wait(&ready);
    assert(read(fd, &ticks, sizeof(ticks)) == sizeof(ticks));
    printf("blocked %lu %ld\n", (unsigned long)ticks, (long)now(CLOCK_MONOTONIC));
    return NULL;
}

static void arm_while_reading(void) {
    int fd = timerfd_create(CLOCK_MONOTONIC, 0);
    assert(fd >= 0);
    int alias = dup(fd);
    pthread_t thread;
    assert(alias >= 0 && !pthread_barrier_init(&ready, NULL, 2));
    assert(!pthread_create(&thread, NULL, blocked_reader, &fd));
    pthread_barrier_wait(&ready);
    usleep(30000);  /* Let the other thread block in read on the unarmed fd. */
    struct itimerspec ticks = {{0, 16666667}, {0, 100000000}};
    int64_t start = now(CLOCK_MONOTONIC);
    assert(!timerfd_settime(alias, 0, &ticks, NULL));
    close(alias);
    puts("READY");
    assert(getchar() != EOF);
    assert(!pthread_join(thread, NULL));
    printf("armed %ld\n", (long)start);
    close(fd);
}

static pthread_cond_t changed;
static int predicate;

static void *notifier(void *arg) {
    assert(!pthread_mutex_lock(&mutex));
    puts("READY");
    /* Hold the mutex past the kernel timeout during SIGSTOP. On resume
     * notify before the waiter can reacquire it and decide to retry. */
    assert(!nanosleep(&(struct timespec){0, 150000000}, NULL));
    predicate = 1;
    if (!strcmp(arg, "signal")) assert(!pthread_cond_signal(&changed));
    else assert(!pthread_cond_broadcast(&changed));
    assert(!pthread_mutex_unlock(&mutex));
    return NULL;
}

static void wait_for_notification(char *mode) {
    pthread_condattr_t attr;
    pthread_t thread;
    assert(!pthread_condattr_init(&attr));
    assert(!pthread_condattr_setclock(&attr, CLOCK_MONOTONIC));
    assert(!pthread_cond_init(&changed, &attr));
    assert(!pthread_condattr_destroy(&attr));
    assert(!pthread_mutex_lock(&mutex));
    int64_t start = now(CLOCK_MONOTONIC), end = start + 500000000;
    struct timespec deadline = {end / 1000000000, end % 1000000000};
    assert(!pthread_create(&thread, NULL, notifier, mode));
    int rc = 0;
    while (!predicate && !rc) {
        if (!strcmp(mode, "signal"))
            rc = pthread_cond_timedwait(&changed, &mutex, &deadline);
        else
            rc = pthread_cond_clockwait(&changed, &mutex, CLOCK_MONOTONIC, &deadline);
    }
    printf("woke %d %d %.6f\n", rc, predicate, (now(CLOCK_MONOTONIC) - start) / 1e9);
    assert(!pthread_mutex_unlock(&mutex));
    assert(!pthread_join(thread, NULL));
    assert(!pthread_cond_destroy(&changed));
    assert(getchar() != EOF);
}

static void waits(void) {
    const char *cases[] = {"driver", "nanosleep", "relative", "absolute", "cond", "realtime",
                           "explicit", "sem", "mutex", "readlock", "writelock", "futex",
                           "futex_relative", "pi2"};
    enum { count = sizeof(cases) / sizeof(cases[0]) };
    pthread_t threads[count];
    assert(!pthread_mutex_lock(&mutex));
    assert(!pthread_rwlock_wrlock(&rwlock));
    assert(!syscall(SYS_futex, &pi, FUTEX_LOCK_PI_PRIVATE, 0, NULL, NULL, 0));
    assert(!sem_init(&sem, 0, 0));
    assert(!pthread_barrier_init(&ready, NULL, count + 1));
    for (int i = 0; i < count; ++i)
        assert(!pthread_create(&threads[i], NULL, waiter, (void *)cases[i]));
    int timer = tick_timer();
    pthread_barrier_wait(&ready);
    puts("READY");
    assert(getchar() != EOF);
    uint64_t ticks;
    assert(read(timer, &ticks, sizeof(ticks)) == sizeof(ticks));
    printf("ticks %lu\n", (unsigned long)ticks);
    close(timer);

    /* After the pause, virtual absolute time is several seconds in the past
     * on the kernel clock. An untranslated timer would fire immediately. */
    int fd = timerfd_create(CLOCK_BOOTTIME, 0);
    int64_t start = now(CLOCK_BOOTTIME), end = start + 150000000;
    struct itimerspec once = {.it_value = {end / 1000000000, end % 1000000000}};
    assert(fd >= 0 && !timerfd_settime(fd, TFD_TIMER_ABSTIME, &once, NULL));
    assert(read(fd, &ticks, sizeof(ticks)) == sizeof(ticks) && ticks == 1);
    printf("timer %.6f\n", (now(CLOCK_BOOTTIME) - start) / 1e9);
    close(fd);
    for (int i = 0; i < count; ++i) assert(!pthread_join(threads[i], NULL));
    assert(!syscall(SYS_futex, &pi, FUTEX_UNLOCK_PI_PRIVATE, 0, NULL, NULL, 0));
}

static void *legacy_pi(void *arg) {
    (void)arg;
    /* Unlike PI2, this operation always consumes absolute realtime. */
    int64_t start = now(CLOCK_MONOTONIC), end = now(CLOCK_REALTIME) + 80000000;
    struct timespec deadline = {end / 1000000000, end % 1000000000};
    assert(syscall(SYS_futex, &pi, FUTEX_LOCK_PI_PRIVATE, 0, &deadline, NULL, 0) == -1
           && errno == ETIMEDOUT);
    printf("legacy_pi %.6f\n", (now(CLOCK_MONOTONIC) - start) / 1e9);
    return NULL;
}

static volatile sig_atomic_t handled;

static void on_signal(int sig) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) _exit(55);
    if (sig == SIGUSR1) ++handled;
}

static void *sleep_or_read(void *arg) {
    int fd = *(int *)arg;
    uint64_t ticks;
    if (fd < 0) nanosleep(&(struct timespec){100, 0}, NULL);
    else read(fd, &ticks, sizeof(ticks));
    return NULL;
}

static void check_cancel(int fd) {
    pthread_t thread;
    void *result;
    assert(!pthread_create(&thread, NULL, sleep_or_read, &fd));
    usleep(10000);
    assert(!pthread_cancel(thread));
    assert(!pthread_join(thread, &result) && result == PTHREAD_CANCELED);
}

static void abi(void) {
    assert(driver_now() - now(CLOCK_MONOTONIC) > 400000000);
    pthread_t thread;
    assert(!syscall(SYS_futex, &pi, FUTEX_LOCK_PI_PRIVATE, 0, NULL, NULL, 0));
    assert(!pthread_create(&thread, NULL, legacy_pi, NULL));
    assert(!pthread_join(thread, NULL));
    assert(!syscall(SYS_futex, &pi, FUTEX_UNLOCK_PI_PRIVATE, 0, NULL, NULL, 0));

    assert(signal(SIGUSR1, on_signal) != SIG_ERR);
    for (int i = 0; i < 1000; ++i) assert(!raise(SIGUSR1));
    printf("signals %d\n", (int)handled);
    assert(signal(SIGALRM, on_signal) != SIG_ERR);
    struct timespec rem = {1, 0};
    ualarm(50000, 0);
    assert(nanosleep(&rem, &rem) == -1 && errno == EINTR);
    printf("remaining %.6f\n", rem.tv_sec + rem.tv_nsec / 1e9);

    int fd = timerfd_create(CLOCK_MONOTONIC, TFD_CLOEXEC);
    assert(fd >= 0);
    check_cancel(-1);
    check_cancel(fd);
    puts("cancellation ok");
    check_oneshot(fd);
    puts("reuse ok");
}

int main(int argc, char **argv) {
    assert(argc == 2);
    setbuf(stdout, NULL);
    if (!strcmp(argv[1], "spin")) readers();
    else if (!strcmp(argv[1], "abi")) abi();
    else if (!strcmp(argv[1], "timer")) arm_while_reading();
    else if (!strcmp(argv[1], "wait")) waits();
    else wait_for_notification(argv[1]);
    return 0;
}
#endif
