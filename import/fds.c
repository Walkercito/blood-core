#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

/// More than the kernel lets into one message.
enum { MOST = 256 };

/// Takes the descriptors of the next message and says how many it had, 0 also at the end of the connection. More than
/// `room` of them, or a message that the kernel had to cut, is an error, and none stays open.
int32_t bc_take_fds(int32_t socket, int32_t *out, size_t room) {
    char byte;
    union {
        struct cmsghdr head;
        char room[CMSG_SPACE(MOST * sizeof(int))];
    } control;
    struct iovec data = {.iov_base = &byte, .iov_len = 1};
    struct msghdr message = {.msg_iov = &data, .msg_iovlen = 1, .msg_control = &control, .msg_controllen = sizeof control};
    ssize_t got;
    do got = recvmsg(socket, &message, MSG_CMSG_CLOEXEC);
    while (got < 0 && errno == EINTR);
    if (got <= 0) return (int32_t)got;

    size_t taken = 0;
    int bad = (message.msg_flags & MSG_CTRUNC) != 0;
    for (struct cmsghdr *one = CMSG_FIRSTHDR(&message); one; one = CMSG_NXTHDR(&message, one)) {
        if (one->cmsg_level != SOL_SOCKET || one->cmsg_type != SCM_RIGHTS) continue;
        size_t count = (one->cmsg_len - CMSG_LEN(0)) / sizeof(int);
        for (size_t i = 0; i < count; i++) {
            int fd;
            memcpy(&fd, CMSG_DATA(one) + i * sizeof fd, sizeof fd);
            if (taken < room) {
                out[taken++] = fd;
            } else {
                bad = 1;
                close(fd);
            }
        }
    }
    if (!bad) return (int32_t)taken;
    while (taken) close(out[--taken]);
    errno = EMSGSIZE;
    return -1;
}
