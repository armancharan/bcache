// Linux test interposer for power_cut.py. Only use on its private, tiny fixtures.
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

static void record(const char *line) {
    int fd = open("../events", O_CREAT | O_APPEND | O_WRONLY, 0600);
    if (fd < 0 || write(fd, line, strlen(line)) != (ssize_t)strlen(line)) abort();
    close(fd);
}

static int matches(int fd, const char *name) {
    struct stat a, b;
    return !fstat(fd, &a) && !stat(name, &b) && a.st_dev == b.st_dev && a.st_ino == b.st_ino;
}

// A directory sync captures names and inode numbers, never file contents.
static void directory(void) {
    DIR *d = opendir("appendonlydir");
    if (!d) abort();
    char line[4096] = "D";
    struct dirent *e;
    while ((e = readdir(d))) {
        if (e->d_name[0] == '.') continue;
        size_t n = strlen(line);
        int k = snprintf(line+n, sizeof(line)-n, " %lu:%s", (unsigned long)e->d_ino, e->d_name);
        if (k < 0 || (size_t)k >= sizeof(line)-n-1) abort();
    }
    closedir(d);
    record(strcat(line, "\n"));
}

static void contents(int fd, unsigned long ino) {
    char path[64], out[] = "../image-XXXXXX", buf[8192];
    snprintf(path, sizeof(path), "/proc/self/fd/%d", fd);
    int src = open(path, O_RDONLY), dst = mkstemp(out);
    if (src < 0 || dst < 0) abort();
    ssize_t n;
    while ((n = read(src, buf, sizeof(buf))) > 0)
        if (write(dst, buf, n) != n) abort();
    if (n < 0) abort();
    close(src);
    close(dst);
    snprintf(buf, sizeof(buf), "F %lu %s\n", ino, out+3);
    record(buf);
}

static void pause_at(const char *arm, const char *paused) {
    if (access(arm, F_OK)) return;
    if (rename(arm, paused)) abort();
    for (int i = 0; !access(paused, F_OK); ++i) {
        if (i >= 10000) abort();
        usleep(1000);
    }
}

// Freeze the first readiness snapshot so the next writer is guaranteed
// to arrive after it, independently of client and server scheduling.
int epoll_wait(int fd, struct epoll_event *events, int max, int timeout) {
    int n = syscall(SYS_epoll_pwait, fd, events, max, timeout, NULL, 0);
    if (n > 0) pause_at("../snapshot", "../captured");
    return n;
}

static int synced(int fd, int call) {
    struct stat st;
    if (fstat(fd, &st)) return -1;
    int dir = S_ISDIR(st.st_mode) && matches(fd, "appendonlydir");
    if (dir && !access("../inject", F_OK)) {
        record("E\n");
        errno = EIO;
        return -1;
    }
    if (S_ISREG(st.st_mode)) pause_at("../hold-sync", "../before-sync");
    if (S_ISREG(st.st_mode) && !access("../fail-data", F_OK)) {
        record("X\n");
        errno = EIO;
        return -1;
    }
    int rc = syscall(call, fd);
    if (rc) return rc;
    if (dir) directory();
    else if (S_ISDIR(st.st_mode) && matches(fd, ".") && !access("appendonlydir", F_OK))
        record("P\n");
    else if (S_ISREG(st.st_mode)) {
        contents(fd, st.st_ino);
        // Hold the result after capturing exactly what this sync covered.
        pause_at("../pause", "../parked");
    }
    return 0;
}
int fsync(int fd) { return synced(fd, SYS_fsync); }
int fdatasync(int fd) { return synced(fd, SYS_fdatasync); }

int rename(const char *from, const char *to) {
    int rc = syscall(SYS_renameat, AT_FDCWD, from, AT_FDCWD, to);
    if (!rc && strstr(to, ".manifest")) {
        struct stat st;
        char line[64];
        if (stat(to, &st)) abort();
        snprintf(line, sizeof(line), "R %lu\n", (unsigned long)st.st_ino);
        record(line);
        if (!access("../after", F_OK) && syscall(SYS_renameat, AT_FDCWD, "../after",
                                                 AT_FDCWD, "../inject")) abort();
    }
    return rc;
}
