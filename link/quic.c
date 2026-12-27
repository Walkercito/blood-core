/*
 * Reduced from pkg/quic of Blood, Copyright (c) 2026 Anomaly, MIT License.
 * The full notice is in LICENSE.blood-quic.
 */
#define _GNU_SOURCE
#include "native.h"

#include <errno.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/uio.h>

#include <ngtcp2/ngtcp2.h>
#include <ngtcp2/ngtcp2_crypto.h>
#include <ngtcp2/ngtcp2_crypto_ossl.h>
#include <openssl/crypto.h>
#include <openssl/err.h>
#include <openssl/rand.h>
#include <openssl/x509_vfy.h>

enum {
    CID_LEN = 16,
    RING = 256 * 1024,
    STRANGER_WINDOW = 64 * 1024,
    STRANGER_STREAMS = 1,
    MEMBER_WINDOW = 1024 * 1024,
    MEMBER_STREAMS = 64,
    MAX_PACKET = 1452,
    REASON_MAX = 128,
    MAX_CLOSE_REPEATS = 8,
};

static const uint64_t IDLE_TIMEOUT = 30 * NGTCP2_SECONDS;
static const uint64_t KEEP_ALIVE = 10 * NGTCP2_SECONDS;
static const uint64_t HANDSHAKE_TIMEOUT = 10 * NGTCP2_SECONDS;
static const uint64_t TOKEN_LIFE = 10 * NGTCP2_SECONDS;

static const unsigned char ALPN[] = {4, 'b', 'c', '/', '1'};
static const unsigned char RAW_KEY_ONLY[] = {TLSEXT_cert_type_rpk};
static const char GROUP[] = "X25519MLKEM768";
static const char SIGNATURE[] = "ed25519";
static const char RESET_CONTEXT[] = "bc stateless reset v1";

enum { STATE_READY = 1, STATE_CLOSED = 2 };
enum { PACKET_NONE, PACKET_SHORT, PACKET_INITIAL, PACKET_LONG };
enum { READY_READ = 1, READY_WRITE = 2, READY_NEW = 4 };
enum { RECV_MORE, RECV_FIN, RECV_RESET, RECV_GONE };

enum closer {
    CLOSER_NONE,
    CLOSER_LOCAL,
    CLOSER_PEER,
    CLOSER_PROTOCOL,
    CLOSER_IDLE,
    CLOSER_HANDSHAKE_TIMEOUT,
    CLOSER_RESET,
    CLOSER_WRONG_KEY,
};

typedef struct {
    uint32_t kind;
    uint32_t slot;
    uint32_t tag;
    uint32_t dcid_len;
    uint8_t dcid[20];
} bq_head;

typedef struct {
    uint64_t code;
    uint32_t closer;
    uint32_t len;
    uint8_t reason[REASON_MAX];
} bq_end;

typedef struct {
    int64_t id;
    uint32_t bits;
    uint32_t pad;
} bq_ready;

typedef struct {
    SSL_CTX *tls, *tcp;
    uint8_t token_secret[32];
    uint8_t reset_secret[32];
} bq_self;

typedef struct bq_stream {
    struct bq_stream *next;
    int64_t id;
    uint8_t *tx, *rx;
    uint64_t tx_acked, tx_sent, tx_end;
    uint64_t rx_read, rx_end;
    uint64_t reset_code;
    uint32_t ready;
    uint8_t tx_fin, tx_fin_sent, tx_shut, starved, blocked;
    uint8_t rx_fin, rx_reset, closed, dropped;
} bq_stream;

typedef struct {
    ngtcp2_conn *conn;
    ngtcp2_crypto_ossl_ctx *octx;
    ngtcp2_crypto_conn_ref ref;
    SSL *ssl;
    bq_self *self;
    bq_stream *streams;
    uint32_t slot, tag;
    uint32_t state;
    int client, admitted, close_wanted, wrong_key;
    uint8_t peer[KEY_LEN];
    ngtcp2_ccerr close_error;
    bq_end end;
    uint8_t last[NGTCP2_MAX_UDP_PAYLOAD_SIZE];
    size_t last_len;
    uint32_t last_repeats;
    bq_addr last_to;
    bq_addr proved;
} bq_conn;

static void put_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static uint32_t get_u32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

static void must_random(uint8_t *out, size_t len) {
    if (RAND_bytes(out, (int)len) != 1) abort();
}

void bq_random(uint8_t *out, size_t len) {
    must_random(out, len);
}

void bq_hash(const uint8_t *in, size_t len, uint8_t *out) {
    if (EVP_Digest(in, len, out, NULL, EVP_sha256(), NULL) != 1) abort();
}

int32_t bq_same(const uint8_t *a, const uint8_t *b, size_t len) {
    return CRYPTO_memcmp(a, b, len) == 0;
}

void bq_public(const uint8_t *seed, uint8_t *out) {
    size_t len = KEY_LEN;
    EVP_PKEY *key = EVP_PKEY_new_raw_private_key(EVP_PKEY_ED25519, NULL, seed, KEY_LEN);
    if (!key || EVP_PKEY_get_raw_public_key(key, out, &len) != 1) abort();
    EVP_PKEY_free(key);
}

void bq_sign(const uint8_t *seed, const uint8_t *msg, size_t len, uint8_t *sig) {
    size_t sig_len = 64;
    EVP_PKEY *key = EVP_PKEY_new_raw_private_key(EVP_PKEY_ED25519, NULL, seed, KEY_LEN);
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    if (!key || !ctx || EVP_DigestSignInit(ctx, NULL, NULL, NULL, key) != 1 ||
        EVP_DigestSign(ctx, sig, &sig_len, msg, len) != 1)
        abort();
    EVP_MD_CTX_free(ctx);
    EVP_PKEY_free(key);
}

int32_t bq_verify(const uint8_t *public_key, const uint8_t *msg, size_t len, const uint8_t *sig) {
    EVP_PKEY *key = EVP_PKEY_new_raw_public_key(EVP_PKEY_ED25519, NULL, public_key, KEY_LEN);
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    int ok = key && ctx && EVP_DigestVerifyInit(ctx, NULL, NULL, NULL, key) == 1 &&
             EVP_DigestVerify(ctx, sig, 64, msg, len) == 1;
    EVP_MD_CTX_free(ctx);
    EVP_PKEY_free(key);
    ERR_clear_error();
    return ok ? 0 : -1;
}

void bq_to_sockaddr(const bq_addr *a, struct sockaddr_in6 *out) {
    memset(out, 0, sizeof *out);
    out->sin6_family = AF_INET6;
    memcpy(&out->sin6_addr, a->ip, 16);
    out->sin6_port = htons((uint16_t)a->port);
    out->sin6_scope_id = a->scope;
}

void bq_from_sockaddr(const struct sockaddr_in6 *in, bq_addr *out) {
    memcpy(out->ip, &in->sin6_addr, 16);
    out->port = ntohs(in->sin6_port);
    out->scope = in->sin6_scope_id;
    memset(out->near, 0, 16);
}

int bq_from_any(const struct sockaddr *in, bq_addr *out) {
    struct sockaddr_in6 sa = {.sin6_family = AF_INET6};
    if (in->sa_family == AF_INET) {
        const struct sockaddr_in *v4 = (const struct sockaddr_in *)in;
        sa.sin6_port = v4->sin_port;
        sa.sin6_addr.s6_addr[10] = sa.sin6_addr.s6_addr[11] = 0xff;
        memcpy(sa.sin6_addr.s6_addr + 12, &v4->sin_addr, 4);
    } else if (in->sa_family == AF_INET6) sa = *(const struct sockaddr_in6 *)in;
    else return 0;
    bq_from_sockaddr(&sa, out);
    return 1;
}

typedef struct {
    struct sockaddr_in6 near, far;
} ends;

/// The side that dialed leaves its own address to the system, so that it can change its network. There the near end
/// repeats the far one, because ngtcp2 moves a connection only when its near end changes.
static ngtcp2_path path_to(const bq_addr *to, int client, ends *e) {
    bq_to_sockaddr(to, &e->far);
    e->near = e->far;
    if (!client) {
        memcpy(&e->near.sin6_addr, to->near, 16);
        e->near.sin6_port = 0;
        e->near.sin6_scope_id = 0;
    }
    return (ngtcp2_path){
        .local = {.addr = (ngtcp2_sockaddr *)&e->near, .addrlen = sizeof e->near},
        .remote = {.addr = (ngtcp2_sockaddr *)&e->far, .addrlen = sizeof e->far},
    };
}

static void from_path(const ngtcp2_path *path, int client, bq_addr *out) {
    bq_from_sockaddr((const struct sockaddr_in6 *)path->remote.addr, out);
    if (!client) memcpy(out->near, &((const struct sockaddr_in6 *)path->local.addr)->sin6_addr, 16);
}

int32_t bq_udp_tune(int32_t fd, uint32_t buffer) {
    int size = (int)buffer, on = 1;
    setsockopt(fd, IPPROTO_IPV6, IPV6_RECVPKTINFO, &on, sizeof on);
    setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &size, sizeof size);
    setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof size);
#ifdef __APPLE__
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
    setsockopt(fd, IPPROTO_IP, IP_DONTFRAG, &on, sizeof on);
    return setsockopt(fd, IPPROTO_IPV6, IPV6_DONTFRAG, &on, sizeof on);
#else
    int probe = IPV6_PMTUDISC_PROBE, probe4 = IP_PMTUDISC_PROBE;
    setsockopt(fd, IPPROTO_IP, IP_MTU_DISCOVER, &probe4, sizeof probe4);
    return setsockopt(fd, IPPROTO_IPV6, IPV6_MTU_DISCOVER, &probe, sizeof probe);
#endif
}

uint32_t bq_udp_port(int32_t fd) {
    struct sockaddr_in6 sa = {0};
    socklen_t len = sizeof sa;
    return getsockname(fd, (struct sockaddr *)&sa, &len) == 0 ? ntohs(sa.sin6_port) : 0;
}

uint32_t bq_local_addrs(bq_addr *out, size_t cap) {
    struct ifaddrs *all;
    uint32_t n = 0;
    if (getifaddrs(&all) != 0) return 0;
    for (struct ifaddrs *a = all; a && n < cap; a = a->ifa_next) {
        if (!a->ifa_addr || !(a->ifa_flags & IFF_UP) || (a->ifa_flags & IFF_LOOPBACK)) continue;
        if (!bq_from_any(a->ifa_addr, &out[n]) || IN6_IS_ADDR_LINKLOCAL((struct in6_addr *)out[n].ip)) continue;
        out[n].port = out[n].scope = 0;
        n++;
    }
    freeifaddrs(all);
    return n;
}

typedef union {
    struct cmsghdr head;
    char room[CMSG_SPACE(sizeof(struct in6_pktinfo))];
} near_note;

int64_t bq_udp_recv(int32_t fd, uint8_t *buf, size_t cap, bq_addr *from) {
    struct sockaddr_in6 sa = {0};
    struct iovec data = {.iov_base = buf, .iov_len = cap};
    near_note note;
    struct msghdr msg = {
        .msg_name = &sa, .msg_namelen = sizeof sa, .msg_iov = &data, .msg_iovlen = 1,
        .msg_control = &note, .msg_controllen = sizeof note,
    };
    ssize_t n;
    do n = recvmsg(fd, &msg, MSG_DONTWAIT);
    while (n < 0 && errno == EINTR);
    if (n < 0) return errno == EAGAIN ? -1 : 0;
    if ((msg.msg_flags & MSG_TRUNC) || !bq_from_any((struct sockaddr *)&sa, from)) return 0;
    for (struct cmsghdr *h = CMSG_FIRSTHDR(&msg); h; h = CMSG_NXTHDR(&msg, h)) {
        if (h->cmsg_level != IPPROTO_IPV6 || h->cmsg_type != IPV6_PKTINFO) continue;
        memcpy(from->near, CMSG_DATA(h) + offsetof(struct in6_pktinfo, ipi6_addr), 16);
    }
    return n;
}

int32_t bq_udp_send(int32_t fd, const uint8_t *buf, size_t len, const bq_addr *to) {
    static const uint8_t any[16];
    struct sockaddr_in6 sa;
    struct iovec data = {.iov_base = (void *)buf, .iov_len = len};
    near_note note = {0};
    struct msghdr msg = {.msg_name = &sa, .msg_namelen = sizeof sa, .msg_iov = &data, .msg_iovlen = 1};
    ssize_t n;
    bq_to_sockaddr(to, &sa);
    if (memcmp(to->near, any, 16) != 0) {
        msg.msg_control = &note;
        msg.msg_controllen = sizeof note;
        note.head.cmsg_level = IPPROTO_IPV6;
        note.head.cmsg_type = IPV6_PKTINFO;
        note.head.cmsg_len = CMSG_LEN(sizeof(struct in6_pktinfo));
        memcpy(CMSG_DATA(&note.head) + offsetof(struct in6_pktinfo, ipi6_addr), to->near, 16);
#ifdef __APPLE__
        if (IN6_IS_ADDR_V4MAPPED(&sa.sin6_addr)) {
            struct in_pktinfo v4 = {0};
            memcpy(&v4.ipi_spec_dst, to->near + 12, 4);
            msg.msg_controllen = CMSG_SPACE(sizeof v4);
            note.head.cmsg_level = IPPROTO_IP;
            note.head.cmsg_type = IP_PKTINFO;
            note.head.cmsg_len = CMSG_LEN(sizeof v4);
            memcpy(CMSG_DATA(&note.head), &v4, sizeof v4);
        }
#endif
    }
    do n = sendmsg(fd, &msg, MSG_DONTWAIT | MSG_NOSIGNAL);
    while (n < 0 && errno == EINTR);
    return n < 0 && (errno == EAGAIN || errno == ENOBUFS) ? -1 : 0;
}

static int select_alpn(
    SSL *ssl, const unsigned char **out, unsigned char *out_len, const unsigned char *in, unsigned int in_len, void *arg
) {
    (void)ssl;
    (void)arg;
    unsigned char *chosen;
    if (SSL_select_next_proto(&chosen, out_len, ALPN, sizeof ALPN, in, in_len) != OPENSSL_NPN_NEGOTIATED)
        return SSL_TLSEXT_ERR_ALERT_FATAL;
    *out = chosen;
    return SSL_TLSEXT_ERR_OK;
}

int bq_raw_key(X509_STORE_CTX *store, uint8_t *raw) {
    size_t len = KEY_LEN;
    EVP_PKEY *key = X509_STORE_CTX_get0_rpk(store);
    return key && EVP_PKEY_get_id(key) == EVP_PKEY_ED25519 && EVP_PKEY_get_raw_public_key(key, raw, &len) == 1 && len == KEY_LEN;
}

static int check_peer(X509_STORE_CTX *store, void *arg) {
    (void)arg;
    SSL *ssl = X509_STORE_CTX_get_ex_data(store, SSL_get_ex_data_X509_STORE_CTX_idx());
    ngtcp2_crypto_conn_ref *ref = SSL_get_app_data(ssl);
    bq_conn *c = ref->user_data;
    uint8_t raw[KEY_LEN];
    int ok = bq_raw_key(store, raw);
    if (ok && c->client) {
        ok = CRYPTO_memcmp(raw, c->peer, KEY_LEN) == 0;
        c->wrong_key = !ok;
    }
    if (ok) memcpy(c->peer, raw, KEY_LEN);
    X509_STORE_CTX_set_error(store, ok ? X509_V_OK : X509_V_ERR_CERT_REJECTED);
    return ok;
}

void bq_self_free(void *ptr) {
    bq_self *s = ptr;
    if (!s) return;
    SSL_CTX_free(s->tls);
    SSL_CTX_free(s->tcp);
    OPENSSL_cleanse(s, sizeof *s);
    free(s);
}

SSL_CTX *bq_tls_new(EVP_PKEY *key, bq_check *check) {
    SSL_CTX *tls = SSL_CTX_new(TLS_method());
    if (tls && SSL_CTX_set_min_proto_version(tls, TLS1_3_VERSION) == 1 && SSL_CTX_set1_groups_list(tls, GROUP) == 1 &&
        SSL_CTX_set1_sigalgs_list(tls, SIGNATURE) == 1 && SSL_CTX_set1_client_sigalgs_list(tls, SIGNATURE) == 1 &&
        SSL_CTX_set1_client_cert_type(tls, RAW_KEY_ONLY, sizeof RAW_KEY_ONLY) == 1 &&
        SSL_CTX_set1_server_cert_type(tls, RAW_KEY_ONLY, sizeof RAW_KEY_ONLY) == 1 &&
        SSL_CTX_use_PrivateKey(tls, key) == 1 && SSL_CTX_set_num_tickets(tls, 0) == 1) {
        SSL_CTX_set_session_cache_mode(tls, SSL_SESS_CACHE_OFF);
        SSL_CTX_set_options(tls, SSL_OP_NO_TICKET);
        SSL_CTX_set_verify(tls, SSL_VERIFY_PEER | SSL_VERIFY_FAIL_IF_NO_PEER_CERT, NULL);
        SSL_CTX_set_cert_verify_callback(tls, check, NULL);
        return tls;
    }
    SSL_CTX_free(tls);
    return NULL;
}

SSL_CTX *bq_self_tcp(void *self) {
    return ((bq_self *)self)->tcp;
}

void *bq_self_new(const uint8_t *seed) {
    uint8_t salted[sizeof RESET_CONTEXT + KEY_LEN];
    bq_self *s = calloc(1, sizeof *s);
    EVP_PKEY *key = EVP_PKEY_new_raw_private_key(EVP_PKEY_ED25519, NULL, seed, KEY_LEN);
    if (s && key) {
        s->tls = bq_tls_new(key, check_peer);
        s->tcp = bq_tcp_tls(key);
    }
    int ok = ngtcp2_crypto_ossl_init() == 0 && s && s->tls && s->tcp && SSL_CTX_set_alpn_protos(s->tls, ALPN, sizeof ALPN) == 0;
    if (ok) {
        SSL_CTX_set_alpn_select_cb(s->tls, select_alpn, NULL);
        must_random(s->token_secret, sizeof s->token_secret);
        memcpy(salted, RESET_CONTEXT, sizeof RESET_CONTEXT);
        memcpy(salted + sizeof RESET_CONTEXT, seed, KEY_LEN);
        bq_hash(salted, sizeof salted, s->reset_secret);
        OPENSSL_cleanse(salted, sizeof salted);
    }
    EVP_PKEY_free(key);
    if (ok) return s;
    bq_self_free(s);
    return NULL;
}

static void fill_cid(ngtcp2_cid *cid, uint32_t slot, uint32_t tag) {
    cid->datalen = CID_LEN;
    put_u32(cid->data, slot);
    put_u32(cid->data + 4, tag);
    must_random(cid->data + 8, CID_LEN - 8);
}

void bq_read_head(const uint8_t *pkt, size_t len, bq_head *out) {
    ngtcp2_version_cid v;
    memset(out, 0, sizeof *out);
    if (len == 0 || ngtcp2_pkt_decode_version_cid(&v, pkt, len, CID_LEN) != 0) return;
    if (v.dcidlen > sizeof out->dcid || (v.version != 0 && v.version != NGTCP2_PROTO_VER_V1)) return;
    out->kind = v.version == 0 ? PACKET_SHORT : (pkt[0] & 0x30) == 0 ? PACKET_INITIAL : PACKET_LONG;
    out->dcid_len = (uint32_t)v.dcidlen;
    memcpy(out->dcid, v.dcid, v.dcidlen);
    if (v.dcidlen == CID_LEN) {
        out->slot = get_u32(v.dcid);
        out->tag = get_u32(v.dcid + 4);
    }
}

static int open_token(bq_self *self, const ngtcp2_pkt_hd *hd, const bq_addr *from, uint64_t now, ngtcp2_cid *odcid) {
    struct sockaddr_in6 sa;
    bq_to_sockaddr(from, &sa);
    return ngtcp2_crypto_verify_retry_token2(
        odcid, hd->token, hd->tokenlen, self->token_secret, sizeof self->token_secret, hd->version,
        (ngtcp2_sockaddr *)&sa, sizeof sa, &hd->dcid, TOKEN_LIFE, now
    );
}

int64_t bq_greet(
    void *ptr, const uint8_t *pkt, size_t len, const bq_addr *from, uint64_t now, uint8_t *out, size_t cap
) {
    bq_self *self = ptr;
    ngtcp2_pkt_hd hd;
    ngtcp2_cid scid, odcid;
    uint8_t token[NGTCP2_CRYPTO_MAX_RETRY_TOKENLEN2];
    struct sockaddr_in6 sa;
    if (len < NGTCP2_MAX_UDP_PAYLOAD_SIZE || ngtcp2_accept(&hd, pkt, len) != 0) return -1;
    if (hd.tokenlen > 0) return open_token(self, &hd, from, now, &odcid) == 0 ? 0 : -1;
    bq_to_sockaddr(from, &sa);
    scid.datalen = CID_LEN;
    must_random(scid.data, CID_LEN);
    ngtcp2_ssize token_len = ngtcp2_crypto_generate_retry_token2(
        token, self->token_secret, sizeof self->token_secret, hd.version, (ngtcp2_sockaddr *)&sa, sizeof sa, &scid,
        &hd.dcid, now
    );
    if (token_len < 0) return -1;
    ngtcp2_ssize n =
        ngtcp2_crypto_write_retry(out, cap, hd.version, &hd.scid, &scid, &hd.dcid, token, (size_t)token_len);
    return n > 0 ? n : -1;
}

int64_t bq_forget(void *ptr, const uint8_t *dcid, size_t trigger_len, uint8_t *out, size_t cap) {
    bq_self *self = ptr;
    ngtcp2_cid cid = {.datalen = CID_LEN};
    ngtcp2_stateless_reset_token token;
    uint8_t noise[NGTCP2_MIN_STATELESS_RESET_RANDLEN + 16];
    size_t noise_len = sizeof noise;
    if (trigger_len <= NGTCP2_STATELESS_RESET_TOKENLEN + NGTCP2_MIN_STATELESS_RESET_RANDLEN) return -1;
    if (trigger_len <= NGTCP2_STATELESS_RESET_TOKENLEN + noise_len) noise_len = trigger_len - NGTCP2_STATELESS_RESET_TOKENLEN - 1;
    memcpy(cid.data, dcid, CID_LEN);
    must_random(noise, noise_len);
    if (ngtcp2_crypto_generate_stateless_reset_token(token.data, self->reset_secret, sizeof self->reset_secret, &cid))
        return -1;
    return ngtcp2_pkt_write_stateless_reset2(out, cap, &token, noise, noise_len);
}

static ngtcp2_conn *conn_of(ngtcp2_crypto_conn_ref *ref) {
    return ((bq_conn *)ref->user_data)->conn;
}

static void on_rand(uint8_t *out, size_t len, const ngtcp2_rand_ctx *ctx) {
    (void)ctx;
    must_random(out, len);
}

static int on_new_cid(ngtcp2_conn *conn, ngtcp2_cid *cid, ngtcp2_stateless_reset_token *token, size_t len, void *user) {
    (void)conn;
    bq_conn *c = user;
    if (len != CID_LEN) return NGTCP2_ERR_CALLBACK_FAILURE;
    fill_cid(cid, c->slot, c->tag);
    return ngtcp2_crypto_generate_stateless_reset_token(
               token->data, c->self->reset_secret, sizeof c->self->reset_secret, cid
           ) == 0
               ? 0
               : NGTCP2_ERR_CALLBACK_FAILURE;
}

static int on_handshake(ngtcp2_conn *conn, void *user) {
    (void)conn;
    bq_conn *c = user;
    const unsigned char *name = NULL;
    unsigned int len = 0;
    SSL_get0_alpn_selected(c->ssl, &name, &len);
    if (len != sizeof ALPN - 1 || memcmp(name, ALPN + 1, len) != 0) return NGTCP2_ERR_CALLBACK_FAILURE;
    c->state |= STATE_READY;
    return 0;
}

static int on_path(
    ngtcp2_conn *conn, uint32_t flags, const ngtcp2_path *path, const ngtcp2_path *fallback,
    ngtcp2_path_validation_result result, void *user
) {
    (void)conn, (void)flags, (void)fallback;
    bq_conn *c = user;
    if (result == NGTCP2_PATH_VALIDATION_RESULT_SUCCESS) from_path(path, c->client, &c->proved);
    return 0;
}

static int on_reset(ngtcp2_conn *conn, const ngtcp2_pkt_stateless_reset2 *sr, void *user) {
    (void)conn;
    (void)sr;
    ((bq_conn *)user)->end.closer = CLOSER_RESET;
    return 0;
}

static bq_stream *add_stream(bq_conn *c, int64_t id) {
    bq_stream *s = calloc(1, sizeof *s);
    if (!s) return NULL;
    s->id = id;
    bq_stream **at = &c->streams;
    while (*at) at = &(*at)->next;
    *at = s;
    return s;
}

static void free_stream(bq_conn *c, bq_stream *s) {
    bq_stream **at = &c->streams;
    while (*at != s) at = &(*at)->next;
    *at = s->next;
    free(s->tx);
    free(s->rx);
    if (c->conn && !ngtcp2_conn_is_local_stream(c->conn, s->id)) ngtcp2_conn_extend_max_streams_bidi(c->conn, 1);
    free(s);
}

static bq_stream *find_stream(bq_conn *c, int64_t id) {
    bq_stream *s = c->streams;
    while (s && (s->id != id || s->dropped)) s = s->next;
    return s;
}

static int on_stream_open(ngtcp2_conn *conn, int64_t id, void *user) {
    bq_stream *s = add_stream(user, id);
    if (!s) return NGTCP2_ERR_CALLBACK_FAILURE;
    s->ready = READY_NEW;
    return ngtcp2_conn_set_stream_user_data(conn, id, s) == 0 ? 0 : NGTCP2_ERR_CALLBACK_FAILURE;
}

static int on_stream_data(
    ngtcp2_conn *conn, uint32_t flags, int64_t id, uint64_t offset, const uint8_t *data, size_t len, void *user,
    void *stream_user
) {
    (void)id;
    (void)offset;
    (void)user;
    bq_stream *s = stream_user;
    if (!s || s->dropped) {
        ngtcp2_conn_extend_max_offset(conn, len);
        return 0;
    }
    if (len > RING - (s->rx_end - s->rx_read)) return NGTCP2_ERR_CALLBACK_FAILURE;
    if (len > 0) {
        if (!s->rx && !(s->rx = malloc(RING))) return NGTCP2_ERR_CALLBACK_FAILURE;
        size_t at = s->rx_end % RING, first = len < RING - at ? len : RING - at;
        memcpy(s->rx + at, data, first);
        memcpy(s->rx, data + first, len - first);
        s->rx_end += len;
    }
    if (flags & NGTCP2_STREAM_DATA_FLAG_FIN) s->rx_fin = 1;
    s->ready |= READY_READ;
    return 0;
}

static int on_acked(ngtcp2_conn *conn, int64_t id, uint64_t offset, uint64_t len, void *user, void *stream_user) {
    (void)conn;
    (void)id;
    (void)user;
    bq_stream *s = stream_user;
    if (!s) return 0;
    s->tx_acked = offset + len;
    if (s->starved) {
        s->starved = 0;
        s->ready |= READY_WRITE;
    }
    if (s->tx_acked == s->tx_end) {
        free(s->tx);
        s->tx = NULL;
    }
    return 0;
}

static int on_stream_reset(
    ngtcp2_conn *conn, int64_t id, uint64_t final_size, uint64_t code, void *user, void *stream_user
) {
    (void)conn;
    (void)id;
    (void)final_size;
    (void)user;
    bq_stream *s = stream_user;
    if (!s) return 0;
    s->rx_reset = 1;
    s->reset_code = code;
    s->ready |= READY_READ;
    return 0;
}

static int on_stop_sending(ngtcp2_conn *conn, int64_t id, uint64_t code, void *user, void *stream_user) {
    (void)conn;
    (void)id;
    (void)user;
    bq_stream *s = stream_user;
    if (!s) return 0;
    s->tx_shut = 1;
    s->reset_code = code;
    s->ready |= READY_WRITE;
    return 0;
}

static int on_stream_close(ngtcp2_conn *conn, uint32_t flags, int64_t id, uint64_t code, void *user, void *stream_user) {
    (void)conn;
    (void)flags;
    (void)id;
    (void)code;
    bq_stream *s = stream_user;
    if (!s) return 0;
    s->closed = 1;
    s->tx_shut = 1;
    s->ready |= READY_READ | READY_WRITE;
    if (s->dropped) free_stream(user, s);
    return 0;
}

void bq_conn_free(void *ptr) {
    bq_conn *c = ptr;
    if (!c) return;
    if (c->ssl) SSL_set_app_data(c->ssl, NULL);
    ngtcp2_conn_del(c->conn);
    c->conn = NULL;
    ngtcp2_crypto_ossl_ctx_del(c->octx);
    SSL_free(c->ssl);
    while (c->streams) free_stream(c, c->streams);
    free(c);
}

static bq_conn *new_conn(
    bq_self *self, const uint8_t *peer, const ngtcp2_pkt_hd *hd, const ngtcp2_cid *odcid, const bq_addr *remote,
    uint32_t slot, uint32_t tag, uint64_t now
) {
    int client = hd == NULL;
    bq_conn *c = calloc(1, sizeof *c);
    if (!c) return NULL;
    c->self = self;
    c->slot = slot;
    c->tag = tag;
    c->client = client;
    c->proved = *remote;
    if (client) memcpy(c->peer, peer, KEY_LEN);
    c->ref.get_conn = conn_of;
    c->ref.user_data = c;

    ngtcp2_callbacks cb = {
        .client_initial = client ? ngtcp2_crypto_client_initial_cb : NULL,
        .recv_retry = client ? ngtcp2_crypto_recv_retry_cb : NULL,
        .recv_client_initial = client ? NULL : ngtcp2_crypto_recv_client_initial_cb,
        .recv_crypto_data = ngtcp2_crypto_recv_crypto_data_cb,
        .encrypt = ngtcp2_crypto_encrypt_cb,
        .decrypt = ngtcp2_crypto_decrypt_cb,
        .hp_mask = ngtcp2_crypto_hp_mask_cb,
        .update_key = ngtcp2_crypto_update_key_cb,
        .delete_crypto_aead_ctx = ngtcp2_crypto_delete_crypto_aead_ctx_cb,
        .delete_crypto_cipher_ctx = ngtcp2_crypto_delete_crypto_cipher_ctx_cb,
        .get_path_challenge_data2 = ngtcp2_crypto_get_path_challenge_data2_cb,
        .version_negotiation = ngtcp2_crypto_version_negotiation_cb,
        .rand = on_rand,
        .get_new_connection_id2 = on_new_cid,
        .handshake_completed = on_handshake,
        .path_validation = on_path,
        .recv_stateless_reset2 = on_reset,
        .stream_open = on_stream_open,
        .recv_stream_data = on_stream_data,
        .acked_stream_data_offset = on_acked,
        .stream_reset = on_stream_reset,
        .recv_stop_sending = on_stop_sending,
        .stream_close = on_stream_close,
    };
    ngtcp2_settings settings;
    ngtcp2_settings_default(&settings);
    settings.initial_ts = now;
    settings.handshake_timeout = HANDSHAKE_TIMEOUT;
    settings.max_tx_udp_payload_size = MAX_PACKET;
    settings.max_window = 0;
    settings.max_stream_window = 0;

    ngtcp2_transport_params params;
    ngtcp2_transport_params_default(&params);
    params.max_idle_timeout = IDLE_TIMEOUT;
    params.initial_max_data = STRANGER_WINDOW;
    params.initial_max_stream_data_bidi_local = RING;
    params.initial_max_stream_data_bidi_remote = RING;
    params.initial_max_streams_bidi = STRANGER_STREAMS;
    params.max_udp_payload_size = MAX_PACKET;
    params.active_connection_id_limit = 8;

    ends at;
    ngtcp2_path path = path_to(remote, client, &at);
    ngtcp2_cid scid, dcid;
    fill_cid(&scid, slot, tag);
    int rv = -1;
    c->ssl = SSL_new(self->tls);
    if (c->ssl && client && ngtcp2_crypto_ossl_configure_client_session(c->ssl) == 0) {
        dcid.datalen = CID_LEN;
        must_random(dcid.data, CID_LEN);
        SSL_set_connect_state(c->ssl);
        rv = ngtcp2_conn_client_new(
            &c->conn, &dcid, &scid, &path, NGTCP2_PROTO_VER_V1, &cb, &settings, &params, NULL, c
        );
    } else if (c->ssl && !client && ngtcp2_crypto_ossl_configure_server_session(c->ssl) == 0) {
        settings.token = hd->token;
        settings.tokenlen = hd->tokenlen;
        settings.token_type = NGTCP2_TOKEN_TYPE_RETRY;
        params.original_dcid = *odcid;
        params.original_dcid_present = 1;
        params.retry_scid = hd->dcid;
        params.retry_scid_present = 1;
        params.stateless_reset_token_present = 1;
        SSL_set_accept_state(c->ssl);
        rv = ngtcp2_crypto_generate_stateless_reset_token(
                 params.stateless_reset_token, self->reset_secret, sizeof self->reset_secret, &scid
             ) ||
             ngtcp2_conn_server_new(&c->conn, &hd->scid, &scid, &path, hd->version, &cb, &settings, &params, NULL, c);
    }
    if (rv != 0 || ngtcp2_crypto_ossl_ctx_new(&c->octx, c->ssl) != 0) {
        bq_conn_free(c);
        return NULL;
    }
    SSL_set_app_data(c->ssl, &c->ref);
    ngtcp2_conn_set_tls_native_handle(c->conn, c->octx);
    ngtcp2_conn_set_keep_alive_timeout(c->conn, KEEP_ALIVE);
    return c;
}

void *bq_dial(void *self, const uint8_t *peer, const bq_addr *to, uint32_t slot, uint32_t tag, uint64_t now) {
    return new_conn(self, peer, NULL, NULL, to, slot, tag, now);
}

void *bq_accept(
    void *self, const uint8_t *pkt, size_t len, const bq_addr *from, uint32_t slot, uint32_t tag, uint64_t now
) {
    ngtcp2_pkt_hd hd;
    ngtcp2_cid odcid;
    if (ngtcp2_accept(&hd, pkt, len) != 0 || hd.tokenlen == 0) return NULL;
    if (open_token(self, &hd, from, now, &odcid) != 0) return NULL;
    return new_conn(self, NULL, &hd, &odcid, from, slot, tag, now);
}

static void finish(bq_conn *c, enum closer closer) {
    if (c->end.closer == CLOSER_NONE) c->end.closer = closer;
    c->state |= STATE_CLOSED;
}

static void fail(bq_conn *c, int rv) {
    ngtcp2_ccerr_default(&c->close_error);
    if (rv == NGTCP2_ERR_CRYPTO)
        ngtcp2_ccerr_set_tls_alert(&c->close_error, ngtcp2_conn_get_tls_alert2(c->conn), NULL, 0);
    else
        ngtcp2_ccerr_set_liberr(&c->close_error, rv, NULL, 0);
    c->end.code = c->close_error.error_code;
    c->close_wanted = 1;
    finish(c, c->wrong_key ? CLOSER_WRONG_KEY : CLOSER_PROTOCOL);
}

static void peer_closed(bq_conn *c) {
    const ngtcp2_ccerr *e = ngtcp2_conn_get_ccerr2(c->conn);
    c->end.code = e->error_code;
    c->end.len = (uint32_t)(e->reasonlen < REASON_MAX ? e->reasonlen : REASON_MAX);
    if (c->end.len > 0) memcpy(c->end.reason, e->reason, c->end.len);
    finish(c, e->type == NGTCP2_CCERR_TYPE_APPLICATION ? CLOSER_PEER : CLOSER_PROTOCOL);
}

static void settle(bq_conn *c, int rv) {
    if (rv == 0 || (c->state & STATE_CLOSED)) return;
    switch (rv) {
    case NGTCP2_ERR_DRAINING:
        peer_closed(c);
        break;
    case NGTCP2_ERR_IDLE_CLOSE:
        finish(c, CLOSER_IDLE);
        break;
    case NGTCP2_ERR_HANDSHAKE_TIMEOUT:
        finish(c, CLOSER_HANDSHAKE_TIMEOUT);
        break;
    case NGTCP2_ERR_DROP_CONN:
    case NGTCP2_ERR_RETRY:
        finish(c, CLOSER_PROTOCOL);
        break;
    default:
        fail(c, rv);
    }
}

void bq_conn_read(void *ptr, const uint8_t *pkt, size_t len, const bq_addr *from, uint64_t now) {
    bq_conn *c = ptr;
    ends at;
    ngtcp2_pkt_info info = {0};
    if (c->state & STATE_CLOSED) {
        if (c->last_len > 0 && c->last_repeats < MAX_CLOSE_REPEATS) {
            c->last_repeats++;
            c->close_wanted = 1;
        }
        return;
    }
    ngtcp2_path path = path_to(from, c->client, &at);
    settle(c, ngtcp2_conn_read_pkt(c->conn, &path, &info, pkt, len, now));
    for (bq_stream *s = c->streams; s; s = s->next) s->blocked = 0;
    ERR_clear_error();
}

void bq_conn_expire(void *ptr, uint64_t now) {
    bq_conn *c = ptr;
    if (!(c->state & STATE_CLOSED)) settle(c, ngtcp2_conn_handle_expiry(c->conn, now));
}

uint64_t bq_conn_expiry(void *ptr) {
    bq_conn *c = ptr;
    return c->state & STATE_CLOSED ? UINT64_MAX : ngtcp2_conn_get_expiry2(c->conn);
}

static int has_work(const bq_stream *s) {
    if (s->blocked || s->tx_shut) return 0;
    return s->tx_sent < s->tx_end || (s->tx_fin && !s->tx_fin_sent);
}

static bq_stream *next_sender(bq_conn *c) {
    bq_stream *s = c->streams;
    while (s && !has_work(s)) s = s->next;
    return s;
}

static void move_to_back(bq_conn *c, bq_stream *s) {
    bq_stream **at = &c->streams;
    if (!s->next) return;
    while (*at != s) at = &(*at)->next;
    *at = s->next;
    while (*at) at = &(*at)->next;
    *at = s;
    s->next = NULL;
}

static size_t gather(const bq_stream *s, ngtcp2_vec vec[2]) {
    size_t at = s->tx_sent % RING, len = (size_t)(s->tx_end - s->tx_sent);
    size_t first = len < RING - at ? len : RING - at;
    if (len == 0) return 0;
    vec[0] = (ngtcp2_vec){s->tx + at, first};
    vec[1] = (ngtcp2_vec){s->tx, len - first};
    return first < len ? 2 : 1;
}

static int64_t write_close(bq_conn *c, uint8_t *out, size_t cap, bq_addr *to, uint64_t now) {
    if (!c->close_wanted) return 0;
    c->close_wanted = 0;
    if (c->last_len == 0) {
        ngtcp2_path_storage ps;
        ngtcp2_pkt_info info;
        ngtcp2_path_storage_zero(&ps);
        ngtcp2_ssize n = ngtcp2_conn_write_connection_close(
            c->conn, &ps.path, &info, c->last, sizeof c->last, &c->close_error, now
        );
        if (n <= 0) return 0;
        c->last_len = (size_t)n;
        from_path(&ps.path, c->client, &c->last_to);
    }
    if (cap < c->last_len) return 0;
    memcpy(out, c->last, c->last_len);
    *to = c->last_to;
    return (int64_t)c->last_len;
}

int64_t bq_conn_write(void *ptr, uint8_t *out, size_t cap, bq_addr *to, uint64_t now) {
    bq_conn *c = ptr;
    ngtcp2_path_storage ps;
    ngtcp2_pkt_info info;
    if (c->state & STATE_CLOSED) return write_close(c, out, cap, to, now);
    ngtcp2_path_storage_zero(&ps);
    for (;;) {
        bq_stream *s = next_sender(c);
        ngtcp2_vec vec[2];
        size_t count = s ? gather(s, vec) : 0;
        uint32_t flags = s ? NGTCP2_WRITE_STREAM_FLAG_MORE : 0;
        ngtcp2_ssize taken = -1;
        if (s && s->tx_fin) flags |= NGTCP2_WRITE_STREAM_FLAG_FIN;
        ngtcp2_ssize n = ngtcp2_conn_writev_stream(
            c->conn, &ps.path, &info, out, cap, &taken, flags, s ? s->id : -1, vec, count, now
        );
        if (s && taken >= 0) {
            s->tx_sent += (uint64_t)taken;
            if (s->tx_fin && s->tx_sent == s->tx_end) s->tx_fin_sent = 1;
            move_to_back(c, s);
        }
        if (n == NGTCP2_ERR_WRITE_MORE) continue;
        if (n == NGTCP2_ERR_STREAM_DATA_BLOCKED) {
            s->blocked = 1;
            continue;
        }
        if (n == NGTCP2_ERR_STREAM_SHUT_WR || n == NGTCP2_ERR_STREAM_NOT_FOUND) {
            s->tx_shut = 1;
            continue;
        }
        if (n < 0) {
            settle(c, (int)n);
            return write_close(c, out, cap, to, now);
        }
        if (n > 0) from_path(&ps.path, c->client, to);
        return n;
    }
}

void bq_conn_sent(void *ptr, uint64_t now) {
    bq_conn *c = ptr;
    if (!(c->state & STATE_CLOSED)) ngtcp2_conn_update_pkt_tx_time(c->conn, now);
}

uint32_t bq_conn_state(void *ptr) {
    return ((bq_conn *)ptr)->state;
}

void bq_conn_peer(void *ptr, uint8_t *key, bq_addr *at) {
    bq_conn *c = ptr;
    memcpy(key, c->peer, KEY_LEN);
    from_path(ngtcp2_conn_get_path2(c->conn), c->client, at);
}

void bq_conn_proved(void *ptr, bq_addr *at) {
    *at = ((bq_conn *)ptr)->proved;
}

void bq_conn_admit(void *ptr) {
    bq_conn *c = ptr;
    if (c->admitted || (c->state & STATE_CLOSED)) return;
    c->admitted = 1;
    ngtcp2_conn_extend_max_offset(c->conn, MEMBER_WINDOW - STRANGER_WINDOW);
    ngtcp2_conn_extend_max_streams_bidi(c->conn, MEMBER_STREAMS - STRANGER_STREAMS);
}

void bq_conn_close(void *ptr, uint64_t code, const uint8_t *reason, size_t len) {
    bq_conn *c = ptr;
    if (c->state & STATE_CLOSED) return;
    c->end.code = code;
    c->end.len = (uint32_t)(len < REASON_MAX ? len : REASON_MAX);
    memcpy(c->end.reason, reason, c->end.len);
    ngtcp2_ccerr_set_application_error(&c->close_error, code, c->end.reason, c->end.len);
    c->close_wanted = 1;
    finish(c, CLOSER_LOCAL);
}

/// The path under the connection is gone, and only silence would show it later.
void bq_conn_lost(void *ptr, const uint8_t *reason, size_t len) {
    bq_conn *c = ptr;
    if (c->state & STATE_CLOSED) return;
    c->end.len = (uint32_t)(len < REASON_MAX ? len : REASON_MAX);
    memcpy(c->end.reason, reason, c->end.len);
    finish(c, CLOSER_IDLE);
}

void bq_conn_end(void *ptr, bq_end *out) {
    *out = ((bq_conn *)ptr)->end;
}

int32_t bq_conn_move(void *ptr, const bq_addr *to, uint64_t now) {
    bq_conn *c = ptr;
    ends at;
    if (!c->client || c->state & STATE_CLOSED) return -1;
    ngtcp2_path path = path_to(to, c->client, &at);
    return ngtcp2_conn_initiate_migration(c->conn, &path, now) == 0 ? 0 : -1;
}

int64_t bq_stream_open(void *ptr) {
    bq_conn *c = ptr;
    int64_t id = -1;
    if ((c->state & (STATE_READY | STATE_CLOSED)) != STATE_READY) return -1;
    if (ngtcp2_conn_open_bidi_stream(c->conn, &id, NULL) != 0) return -1;
    bq_stream *s = add_stream(c, id);
    if (!s) abort();
    ngtcp2_conn_set_stream_user_data(c->conn, id, s);
    return id;
}

int64_t bq_stream_send(void *ptr, int64_t id, const uint8_t *data, size_t len) {
    bq_stream *s = find_stream(ptr, id);
    if (!s || s->tx_shut || s->tx_fin) return -1;
    size_t room = RING - (size_t)(s->tx_end - s->tx_acked), n = len < room ? len : room;
    if (n < len) s->starved = 1;
    if (n == 0) return 0;
    if (!s->tx && !(s->tx = malloc(RING))) return -1;
    size_t at = s->tx_end % RING, first = n < RING - at ? n : RING - at;
    memcpy(s->tx + at, data, first);
    memcpy(s->tx, data + first, n - first);
    s->tx_end += n;
    return (int64_t)n;
}

void bq_stream_finish(void *ptr, int64_t id) {
    bq_stream *s = find_stream(ptr, id);
    if (s) s->tx_fin = 1;
}

int64_t bq_stream_recv(void *ptr, int64_t id, uint8_t *out, size_t cap, uint32_t *state) {
    bq_conn *c = ptr;
    bq_stream *s = find_stream(c, id);
    *state = RECV_GONE;
    if (!s) return 0;
    size_t have = (size_t)(s->rx_end - s->rx_read), n = have < cap ? have : cap;
    if (n > 0) {
        size_t at = s->rx_read % RING, first = n < RING - at ? n : RING - at;
        memcpy(out, s->rx + at, first);
        memcpy(out + first, s->rx, n - first);
        s->rx_read += n;
        if (!(c->state & STATE_CLOSED)) {
            if (!s->closed) ngtcp2_conn_extend_max_stream_offset(c->conn, id, n);
            ngtcp2_conn_extend_max_offset(c->conn, n);
        }
    }
    if (s->rx && s->rx_read == s->rx_end) {
        free(s->rx);
        s->rx = NULL;
    }
    *state = n < have ? RECV_MORE : s->rx_fin ? RECV_FIN : s->rx_reset || s->closed ? RECV_RESET : RECV_MORE;
    return (int64_t)n;
}

void bq_stream_drop(void *ptr, int64_t id, uint64_t code) {
    bq_conn *c = ptr;
    bq_stream *s = find_stream(c, id);
    if (!s) return;
    if (!(c->state & STATE_CLOSED)) {
        ngtcp2_conn_extend_max_offset(c->conn, s->rx_end - s->rx_read);
        if (!s->closed) {
            if (!s->rx_fin && !s->rx_reset) ngtcp2_conn_shutdown_stream_read(c->conn, 0, id, code);
            if (!s->tx_fin && !s->tx_shut) ngtcp2_conn_shutdown_stream_write(c->conn, 0, id, code);
            if (!s->tx_fin) s->tx_shut = 1;
        }
    }
    s->rx_read = s->rx_end;
    s->dropped = 1;
    s->ready = 0;
    if (s->closed || (c->state & STATE_CLOSED)) free_stream(c, s);
}

int32_t bq_next_ready(void *ptr, bq_ready *out) {
    for (bq_stream *s = ((bq_conn *)ptr)->streams; s; s = s->next) {
        if (s->ready && !s->dropped) {
            *out = (bq_ready){.id = s->id, .bits = s->ready};
            s->ready = 0;
            return 1;
        }
    }
    return 0;
}

uint64_t bq_conn_rtt(void *ptr) {
    ngtcp2_conn_info info;
    ngtcp2_conn_get_conn_info2(((bq_conn *)ptr)->conn, &info);
    return info.smoothed_rtt;
}
