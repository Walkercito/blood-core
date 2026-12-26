#include "quic.c"

#include <openssl/x509.h>
#include <stdio.h>
#include <time.h>

enum { ROUNDS = 40, DAMAGED_RUNS = 400, CLIENT_PORT = 1000, SERVER_PORT = 2000 };

typedef struct {
    const char *name;
    void (*spoil)(bq_self *bad, EVP_PKEY *own);
    int welcome;
} hostile;

static uint64_t clock_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}

static void must(int ok, const char *what) {
    if (ok) return;
    fprintf(stderr, "hostile_test: %s\n", what);
    exit(1);
}

static X509 *certificate(EVP_PKEY *key, const EVP_MD *digest) {
    X509 *cert = X509_new();
    X509_set_version(cert, 2);
    ASN1_INTEGER_set(X509_get_serialNumber(cert), 1);
    X509_gmtime_adj(X509_getm_notBefore(cert), 0);
    X509_gmtime_adj(X509_getm_notAfter(cert), 3600);
    X509_set_pubkey(cert, key);
    must(X509_sign(cert, key, digest) > 0, "sign a certificate");
    return cert;
}

static int trust_all(X509_STORE_CTX *store, void *arg) {
    (void)store;
    (void)arg;
    return 1;
}

static void loosen(SSL_CTX *tls) {
    static const unsigned char both[] = {TLSEXT_cert_type_x509, TLSEXT_cert_type_rpk};
    SSL_CTX_set1_client_cert_type(tls, both, sizeof both);
    SSL_CTX_set1_server_cert_type(tls, both, sizeof both);
    SSL_CTX_set1_sigalgs_list(tls, "ed25519:ECDSA+SHA256");
    SSL_CTX_set1_client_sigalgs_list(tls, "ed25519:ECDSA+SHA256");
}

static SSL_CTX *without_key(bq_self *bad) {
    SSL_CTX_free(bad->tls);
    bad->tls = SSL_CTX_new(TLS_method());
    SSL_CTX_set_min_proto_version(bad->tls, TLS1_3_VERSION);
    SSL_CTX_set1_groups_list(bad->tls, GROUP);
    SSL_CTX_set_alpn_protos(bad->tls, ALPN, sizeof ALPN);
    SSL_CTX_set_alpn_select_cb(bad->tls, select_alpn, NULL);
    loosen(bad->tls);
    return bad->tls;
}

static void honest(bq_self *bad, EVP_PKEY *own) {
    (void)bad;
    (void)own;
}

static void x509_right_key(bq_self *bad, EVP_PKEY *own) {
    static const unsigned char x509_only[] = {TLSEXT_cert_type_x509};
    SSL_CTX *tls = without_key(bad);
    X509 *cert = certificate(own, NULL);
    SSL_CTX_set1_client_cert_type(tls, x509_only, sizeof x509_only);
    SSL_CTX_set1_server_cert_type(tls, x509_only, sizeof x509_only);
    must(SSL_CTX_use_certificate(tls, cert) == 1 && SSL_CTX_use_PrivateKey(tls, own) == 1, "use a certificate");
    X509_free(cert);
}

static void p256_key(bq_self *bad, EVP_PKEY *own) {
    (void)own;
    EVP_PKEY *key = EVP_EC_gen("P-256");
    must(SSL_CTX_use_PrivateKey(without_key(bad), key) == 1, "use a P-256 key");
    EVP_PKEY_free(key);
}

static void other_ed25519_key(bq_self *bad, EVP_PKEY *own) {
    (void)own;
    EVP_PKEY *key = EVP_PKEY_Q_keygen(NULL, NULL, "ED25519");
    must(SSL_CTX_use_PrivateKey(bad->tls, key) == 1, "use another key");
    EVP_PKEY_free(key);
}

static void weaker_group(bq_self *bad, EVP_PKEY *own) {
    (void)own;
    SSL_CTX_set1_groups_list(bad->tls, "X25519:P-256");
}

static void other_protocol(bq_self *bad, EVP_PKEY *own) {
    (void)own;
    SSL_CTX_set_alpn_protos(bad->tls, (const unsigned char *)"\x02h3", 3);
    SSL_CTX_set_alpn_select_cb(bad->tls, NULL, NULL);
}

static void no_key(bq_self *bad, EVP_PKEY *own) {
    (void)own;
    without_key(bad);
}

static void flip(uint8_t *packet, int64_t len) {
    uint32_t dice[2];
    must_random((uint8_t *)dice, sizeof dice);
    if (dice[0] % 3 == 0) packet[dice[1] % (uint64_t)len] ^= (uint8_t)(1u << (dice[0] >> 8 & 7));
}

typedef struct {
    int client, server, client_closer, server_closer, same_client_key;
} outcome;

static outcome meet(void *a_self, void *b_self, const uint8_t *b_key, const uint8_t *a_key, int damage) {
    bq_addr at_a = {.ip = {[10] = 255, [11] = 255, 127, 0, 0, 1}, .port = CLIENT_PORT}, at_b = at_a, to;
    at_b.port = SERVER_PORT;
    uint8_t buf[2048], reply[2048];
    bq_conn *a = bq_dial(a_self, b_key, &at_b, 1, 7, clock_ns()), *b = NULL;
    must(a != NULL, "dial");
    outcome out = {0};
    for (int round = 0; round < ROUNDS; round++) {
        int64_t n;
        while ((n = bq_conn_write(a, buf, sizeof buf, &to, clock_ns())) > 0) {
            if (damage) flip(buf, n);
            if (!b) {
                int64_t answer = bq_greet(b_self, buf, (size_t)n, &at_a, clock_ns(), reply, sizeof reply);
                if (answer > 0) {
                    bq_conn_read(a, reply, (size_t)answer, &at_b, clock_ns());
                    break;
                }
                if (answer == 0) b = bq_accept(b_self, buf, (size_t)n, &at_a, 5, 9, clock_ns());
            }
            if (b) bq_conn_read(b, buf, (size_t)n, &at_a, clock_ns());
        }
        while (b && (n = bq_conn_write(b, buf, sizeof buf, &to, clock_ns())) > 0) {
            if (damage) flip(buf, n);
            bq_conn_read(a, buf, (size_t)n, &at_b, clock_ns());
        }
        out.client |= bq_conn_state(a) == STATE_READY;
        out.server |= b && bq_conn_state(b) == STATE_READY;
    }
    out.client = out.client && !(bq_conn_state(a) & STATE_CLOSED);
    out.server = out.server && !(b && bq_conn_state(b) & STATE_CLOSED);
    out.client_closer = (int)a->end.closer;
    out.server_closer = b ? (int)b->end.closer : 0;
    out.same_client_key = b && memcmp(b->peer, a_key, KEY_LEN) == 0;
    bq_conn_free(a);
    bq_conn_free(b);
    return out;
}

int main(void) {
    static const hostile cases[] = {
        {"honest", honest, 1},
        {"X.509 with the right key", x509_right_key, 0},
        {"raw P-256 key", p256_key, 0},
        {"other Ed25519 key", other_ed25519_key, 0},
        {"key exchange without ML-KEM", weaker_group, 0},
        {"other protocol", other_protocol, 0},
        {"no key", no_key, 0},
    };
    uint8_t good_seed[KEY_LEN], good_key[KEY_LEN], bad_seed[KEY_LEN], bad_key[KEY_LEN];
    bq_random(good_seed, KEY_LEN);
    bq_random(bad_seed, KEY_LEN);
    bq_public(good_seed, good_key);
    bq_public(bad_seed, bad_key);
    EVP_PKEY *own = EVP_PKEY_new_raw_private_key(EVP_PKEY_ED25519, NULL, bad_seed, KEY_LEN);
    int wrong = 0;
    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        for (int loose = 0; loose < 2; loose++) {
            bq_self *bad = bq_self_new(bad_seed), *good = bq_self_new(good_seed);
            must(bad && good, "make both sides");
            if (loose) loosen(good->tls);
            cases[i].spoil(bad, own);
            SSL_CTX_set_verify(bad->tls, SSL_VERIFY_PEER, NULL);
            SSL_CTX_set_cert_verify_callback(bad->tls, trust_all, NULL);
            outcome dials = meet(bad, good, good_key, bad_key, 0);
            outcome dialed = meet(good, bad, bad_key, good_key, 0);
            int in = dials.server && dials.same_client_key, out = dialed.client;
            int fine = cases[i].welcome ? in && out : !in && !out;
            wrong += !fine;
            printf(
                "%-4s %-28s %-22s dials us: %-8s closer %d   we dial: %-8s closer %d\n", fine ? "ok" : "BAD", cases[i].name,
                loose ? "(only the last check)" : "", in ? "in" : "refused", dials.server_closer, out ? "in" : "refused",
                dialed.client_closer
            );
            bq_self_free(bad);
            bq_self_free(good);
        }
    }
    bq_self *good = bq_self_new(good_seed);
    must(good != NULL, "make the honest side");
    bq_self *other = bq_self_new(bad_seed);
    int through = 0;
    for (int i = 0; i < DAMAGED_RUNS; i++) {
        outcome o = meet(other, good, good_key, bad_key, 1);
        through += o.client && o.server;
        if (o.server && !o.same_client_key) wrong++;
    }
    printf("ok   %d damaged handshakes, %d still finished\n", DAMAGED_RUNS, through);
    bq_self_free(other);
    EVP_PKEY_free(own);
    bq_self_free(good);
    return wrong != 0;
}
