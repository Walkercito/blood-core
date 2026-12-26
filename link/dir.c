#define _GNU_SOURCE
#include "native.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

enum { IN_USE = -1, UNSAFE = -2, FAILED = -3 };

static int is_ours(const struct stat *st) {
    return !S_ISLNK(st->st_mode) && st->st_uid == geteuid() && !(st->st_mode & (S_IWGRP | S_IWOTH));
}

static int holds_only_ours(int fd) {
    struct stat st;
    struct dirent *e;
    int ours = fstat(fd, &st) == 0 && is_ours(&st);
    int copy = openat(fd, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    DIR *dir = copy < 0 ? NULL : fdopendir(copy);
    if (!dir) {
        if (copy >= 0) close(copy);
        return 0;
    }
    while (ours && (e = readdir(dir))) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        ours = fstatat(fd, e->d_name, &st, AT_SYMLINK_NOFOLLOW) == 0 && is_ours(&st);
    }
    closedir(dir);
    return ours;
}

/// The lock ends with the descriptor, so a crash cannot leave it behind.
int32_t bq_dir_hold(const uint8_t *path, size_t len) {
    char name[4096];
    if (len >= sizeof name || memchr(path, 0, len)) return FAILED;
    memcpy(name, path, len);
    name[len] = 0;
    while (len > 1 && name[len - 1] == '/') name[--len] = 0;
    int fd = open(name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return errno == ELOOP || errno == ENOTDIR ? UNSAFE : FAILED;
    int32_t why = flock(fd, LOCK_EX | LOCK_NB) != 0 ? (errno == EWOULDBLOCK ? IN_USE : FAILED) : holds_only_ours(fd) ? 0 : UNSAFE;
    if (why == 0) return fd;
    close(fd);
    return why;
}
