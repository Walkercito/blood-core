#define _GNU_SOURCE
#include "native.h"

#include <netdb.h>
#include <string.h>
#include <sys/socket.h>

/// Blocks as long as the system waits for its name servers.
uint32_t bq_lookup(const uint8_t *host, size_t len, uint32_t port, bq_addr *out, size_t cap) {
    char name[NI_MAXHOST];
    struct addrinfo want = {.ai_family = AF_UNSPEC, .ai_socktype = SOCK_DGRAM}, *all;
    uint32_t n = 0;
    if (len == 0 || len >= sizeof name || memchr(host, 0, len)) return 0;
    memcpy(name, host, len);
    name[len] = 0;
    if (getaddrinfo(name, NULL, &want, &all) != 0) return 0;
    for (struct addrinfo *a = all; a && n < cap; a = a->ai_next) {
        struct sockaddr_in6 sa = {.sin6_family = AF_INET6, .sin6_port = htons((uint16_t)port)};
        if (a->ai_family == AF_INET) {
            sa.sin6_addr.s6_addr[10] = sa.sin6_addr.s6_addr[11] = 0xff;
            memcpy(sa.sin6_addr.s6_addr + 12, &((struct sockaddr_in *)a->ai_addr)->sin_addr, 4);
        } else if (a->ai_family == AF_INET6) {
            sa.sin6_addr = ((struct sockaddr_in6 *)a->ai_addr)->sin6_addr;
            sa.sin6_scope_id = ((struct sockaddr_in6 *)a->ai_addr)->sin6_scope_id;
        } else continue;
        bq_from_sockaddr(&sa, &out[n++]);
    }
    freeaddrinfo(all);
    return n;
}
