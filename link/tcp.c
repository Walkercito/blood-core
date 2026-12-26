#define _GNU_SOURCE
#include "native.h"

#include <errno.h>
#include <fcntl.h>
#include <netinet/tcp.h>
#include <stdlib.h>
#include <string.h>
#ifdef __APPLE__
#include <sys/event.h>
#else
#include <sys/epoll.h>
#endif
#include <sys/socket.h>
#include <unistd.h>

#include <openssl/bio.h>
#include <openssl/crypto.h>
#include <openssl/err.h>
#include <openssl/x509_vfy.h>

enum {
    BACKLOG = 64,
    /// What the kernel may hold for a peer that takes nothing. The rest waits in the queue, where it can be dropped.
    SEND_BUFFER = 256 * 1024,
    UNSENT = 16 * 1024,
};

typedef struct {
    int fd;
    /// The last call could not write; the poller has to say when it can.
    uint32_t waits;
    SSL *ssl;
    uint8_t relay[KEY_LEN];
} bq_tcp;

/// The BIO of OpenSSL for sockets raises SIGPIPE, which ends a process that did not ask for it.
static int quiet_write(BIO *b, const char *buf, int len) {
    bq_tcp *t = BIO_get_data(b);
    ssize_t n = send(t->fd, buf, (size_t)len, MSG_DONTWAIT | MSG_NOSIGNAL);
    BIO_clear_retry_flags(b);
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) BIO_set_retry_write(b);
    return (int)n;
}

static int quiet_read(BIO *b, char *buf, int len) {
    bq_tcp *t = BIO_get_data(b);
    ssize_t n = recv(t->fd, buf, (size_t)len, MSG_DONTWAIT);
    BIO_clear_retry_flags(b);
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) BIO_set_retry_read(b);
    return (int)n;
}

static long quiet_ctrl(BIO *b, int cmd, long num, void *ptr) {
    (void)b;
    (void)num;
    (void)ptr;
    return cmd == BIO_CTRL_FLUSH;
}

static const BIO_METHOD *quiet_socket(void) {
    static BIO_METHOD *method;
    if (method) return method;
    method = BIO_meth_new(BIO_get_new_index() | BIO_TYPE_SOURCE_SINK, "quiet socket");
    if (!method) return NULL;
    BIO_meth_set_write(method, quiet_write);
    BIO_meth_set_read(method, quiet_read);
    BIO_meth_set_ctrl(method, quiet_ctrl);
    return method;
}

static int check_relay(X509_STORE_CTX *store, void *arg) {
    (void)arg;
    uint8_t raw[KEY_LEN];
    SSL *ssl = X509_STORE_CTX_get_ex_data(store, SSL_get_ex_data_X509_STORE_CTX_idx());
    const bq_tcp *t = SSL_get_app_data(ssl);
    int ok = bq_raw_key(store, raw) && CRYPTO_memcmp(raw, t->relay, KEY_LEN) == 0;
    X509_STORE_CTX_set_error(store, ok ? X509_V_OK : X509_V_ERR_CERT_REJECTED);
    return ok;
}

SSL_CTX *bq_tcp_tls(EVP_PKEY *key) {
    SSL_CTX *tls = bq_tls_new(key, check_relay);
    if (tls) SSL_CTX_set_mode(tls, SSL_MODE_ENABLE_PARTIAL_WRITE | SSL_MODE_ACCEPT_MOVING_WRITE_BUFFER | SSL_MODE_RELEASE_BUFFERS);
    return tls;
}

static bq_tcp *tcp_new(int fd) {
    int on = 1, unsent = UNSENT, size = SEND_BUFFER;
    bq_tcp *t = calloc(1, sizeof *t);
    if (!t) {
        close(fd);
        return NULL;
    }
    t->fd = fd;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
    setsockopt(fd, IPPROTO_TCP, TCP_NOTSENT_LOWAT, &unsent, sizeof unsent);
    setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof size);
    return t;
}

void bq_tcp_free(void *ptr) {
    bq_tcp *t = ptr;
    SSL_free(t->ssl);
    close(t->fd);
    free(t);
}

static int seal(bq_tcp *t, void *self) {
    const BIO_METHOD *method = quiet_socket();
    BIO *b = method ? BIO_new(method) : NULL;
    t->ssl = SSL_new(bq_self_tcp(self));
    if (!b || !t->ssl) {
        BIO_free(b);
        return 0;
    }
    BIO_set_data(b, t);
    BIO_set_init(b, 1);
    SSL_set_bio(t->ssl, b, b);
    SSL_set_app_data(t->ssl, t);
    return 1;
}

/// TLS towards the relay with this key. `name` is only for firewalls that want to see one, and can be empty.
int32_t bq_tcp_seal(void *ptr, void *self, const uint8_t *relay, const uint8_t *name, size_t len) {
    bq_tcp *t = ptr;
    char text[256];
    if (len >= sizeof text || !seal(t, self)) return -1;
    memcpy(t->relay, relay, KEY_LEN);
    memcpy(text, name, len);
    text[len] = 0;
    if (len > 0 && SSL_set_tlsext_host_name(t->ssl, text) != 1) return -1;
    SSL_set_connect_state(t->ssl);
    t->waits = 1;
    return 0;
}

/// A socket that never blocks, that no other program inherits and that raises no SIGPIPE. Passes on -1.
static int own_socket(int fd) {
    if (fd < 0) return fd;
    fcntl(fd, F_SETFL, O_NONBLOCK);
    fcntl(fd, F_SETFD, FD_CLOEXEC);
#ifdef SO_NOSIGPIPE
    int on = 1;
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
#endif
    return fd;
}

void *bq_tcp_dial(const bq_addr *to) {
    struct sockaddr_in6 sa;
    int fd = own_socket(socket(AF_INET6, SOCK_STREAM, 0)), off = 0;
    if (fd < 0) return NULL;
    setsockopt(fd, IPPROTO_IPV6, IPV6_V6ONLY, &off, sizeof off);
    bq_to_sockaddr(to, &sa);
    if (connect(fd, (struct sockaddr *)&sa, sizeof sa) != 0 && errno != EINPROGRESS) {
        close(fd);
        return NULL;
    }
    bq_tcp *t = tcp_new(fd);
    if (t) t->waits = 1;
    return t;
}

/// Listens where the UDP socket is. -1: another program has the port. -2: anything else.
int32_t bq_tcp_listen(int32_t udp) {
    struct sockaddr_in6 sa = {0};
    socklen_t len = sizeof sa;
    int fd = own_socket(socket(AF_INET6, SOCK_STREAM, 0)), on = 1, off = 0;
    if (fd < 0) return -2;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &on, sizeof on);
    setsockopt(fd, IPPROTO_IPV6, IPV6_V6ONLY, &off, sizeof off);
    if (getsockname(udp, (struct sockaddr *)&sa, &len) == 0 && bind(fd, (struct sockaddr *)&sa, len) == 0 &&
        listen(fd, BACKLOG) == 0)
        return fd;
    int taken = errno == EADDRINUSE;
    close(fd);
    return taken ? -1 : -2;
}

/// `state`: 0 nobody waits, 1 the one who waited is here or already gone again, 2 no descriptor is free.
void *bq_tcp_accept(int32_t listener, void *self, bq_addr *from, uint32_t *state) {
    struct sockaddr_in6 sa = {0};
    socklen_t len = sizeof sa;
    int fd = own_socket(accept(listener, (struct sockaddr *)&sa, &len));
    *state = 1;
    if (fd < 0) {
        if (errno == EAGAIN) *state = 0;
        else if (errno == EMFILE || errno == ENFILE || errno == ENOBUFS || errno == ENOMEM) *state = 2;
        return NULL;
    }
    bq_from_sockaddr(&sa, from);
    bq_tcp *t = tcp_new(fd);
    if (!t) return NULL;
    if (!seal(t, self)) {
        bq_tcp_free(t);
        return NULL;
    }
    /// The connection inside proves the client; this one only looks like what firewalls let through.
    SSL_set_verify(t->ssl, SSL_VERIFY_NONE, NULL);
    SSL_set_accept_state(t->ssl);
    return t;
}

int32_t bq_tcp_fd(void *ptr) {
    return ((bq_tcp *)ptr)->fd;
}

/// Reads and clears it.
uint32_t bq_tcp_waits(void *ptr) {
    bq_tcp *t = ptr;
    uint32_t was = t->waits;
    t->waits = 0;
    return was;
}

static int64_t blocked(bq_tcp *t, int rv) {
    int why = SSL_get_error(t->ssl, rv);
    ERR_clear_error();
    if (why == SSL_ERROR_WANT_WRITE) t->waits = 1;
    return why == SSL_ERROR_WANT_WRITE || why == SSL_ERROR_WANT_READ ? 0 : -1;
}

/// 0: nothing now. -1: the connection is over.
int64_t bq_tcp_recv(void *ptr, uint8_t *buf, size_t cap) {
    bq_tcp *t = ptr;
    if (t->ssl) {
        ERR_clear_error();
        int n = SSL_read(t->ssl, buf, (int)cap);
        return n > 0 ? n : blocked(t, n);
    }
    ssize_t n = recv(t->fd, buf, cap, MSG_DONTWAIT);
    if (n > 0) return n;
    return n < 0 && (errno == EAGAIN || errno == EINTR) ? 0 : -1;
}

/// How much it took. -1: the connection is over.
int64_t bq_tcp_send(void *ptr, const uint8_t *buf, size_t len) {
    bq_tcp *t = ptr;
    if (t->ssl) {
        ERR_clear_error();
        int n = SSL_write(t->ssl, buf, (int)len);
        return n > 0 ? n : blocked(t, n);
    }
    ssize_t n = send(t->fd, buf, len, MSG_DONTWAIT | MSG_NOSIGNAL);
    if (n >= 0) return n;
    if (errno != EAGAIN && errno != EINTR) return -1;
    t->waits = 1;
    return 0;
}

#ifdef __APPLE__
int32_t bq_poll_new(void) {
    int fd = kqueue();
    if (fd >= 0) fcntl(fd, F_SETFD, FD_CLOEXEC);
    return fd;
}

int32_t bq_poll_set(int32_t poll, int32_t fd, uint32_t token, uint32_t in, uint32_t out) {
    void *data = (void *)(uintptr_t)token;
    struct kevent e[2];
    EV_SET(&e[0], fd, EVFILT_READ, EV_ADD | (in ? EV_ENABLE : EV_DISABLE), 0, 0, data);
    EV_SET(&e[1], fd, EVFILT_WRITE, EV_ADD | (out ? EV_ENABLE : EV_DISABLE), 0, 0, data);
    return kevent(poll, e, 2, NULL, 0, NULL);
}

/// One descriptor may come twice, once to read and once to write.
uint32_t bq_poll_take(int32_t poll, uint32_t *tokens, size_t cap) {
    static const struct timespec now;
    struct kevent e[64];
    int n = kevent(poll, NULL, 0, e, cap < 64 ? (int)cap : 64, &now);
    for (int i = 0; i < n; i++) tokens[i] = (uint32_t)(uintptr_t)e[i].udata;
    return n < 0 ? 0 : (uint32_t)n;
}
#else
int32_t bq_poll_new(void) {
    return epoll_create1(EPOLL_CLOEXEC);
}

/// `in` and `out` say what to wait for. The first call for a descriptor adds it; its close removes it.
int32_t bq_poll_set(int32_t poll, int32_t fd, uint32_t token, uint32_t in, uint32_t out) {
    struct epoll_event e = {.events = (in ? EPOLLIN : 0) | (out ? EPOLLOUT : 0), .data.u32 = token};
    if (epoll_ctl(poll, EPOLL_CTL_MOD, fd, &e) == 0) return 0;
    return errno == ENOENT ? epoll_ctl(poll, EPOLL_CTL_ADD, fd, &e) : -1;
}

uint32_t bq_poll_take(int32_t poll, uint32_t *tokens, size_t cap) {
    struct epoll_event e[64];
    int n = epoll_wait(poll, e, cap < 64 ? (int)cap : 64, 0);
    for (int i = 0; i < n; i++) tokens[i] = e[i].data.u32;
    return n < 0 ? 0 : (uint32_t)n;
}
#endif

void bq_close(int32_t fd) {
    close(fd);
}
