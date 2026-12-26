#pragma once
#include <netinet/in.h>
#include <stdint.h>

#include <bc_pinned.h>
#include <openssl/evp.h>
#include <openssl/ssl.h>

enum { KEY_LEN = 32 };

typedef struct {
    uint8_t ip[16];
    uint32_t scope;
    uint32_t port;
    uint8_t near[16];
} bq_addr;

typedef int bq_check(X509_STORE_CTX *store, void *arg);

void bq_to_sockaddr(const bq_addr *a, struct sockaddr_in6 *out);
void bq_from_sockaddr(const struct sockaddr_in6 *in, bq_addr *out);
/// TLS 1.3 between raw keys only; `check` is the one place that accepts a peer.
SSL_CTX *bq_tls_new(EVP_PKEY *key, bq_check *check);
/// The key of a peer, or 0 when it is not an Ed25519 key.
int bq_raw_key(X509_STORE_CTX *store, uint8_t *raw);
SSL_CTX *bq_tcp_tls(EVP_PKEY *key);
SSL_CTX *bq_self_tcp(void *self);
