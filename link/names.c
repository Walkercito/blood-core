#define _GNU_SOURCE
#include "native.h"

#include <netdb.h>
#include <string.h>
#include <sys/socket.h>
#ifdef __APPLE__
#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <pwd.h>
#include <stdio.h>
#include <unistd.h>
#include <uuid/uuid.h>
#include <xlocale.h>
#endif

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

#ifdef __APPLE__
/// This user as a line of /etc/passwd, which has only the accounts of the system there. 0 when it does not fit.
uint32_t bq_account(uint8_t *out, size_t cap) {
    struct passwd one, *found = NULL;
    char text[4096];
    if (getpwuid_r(getuid(), &one, text, sizeof text, &found) != 0 || !found) return 0;
    int n = snprintf((char *)out, cap, "%s:x:%u:%u::%s:%s", one.pw_name, one.pw_uid, one.pw_gid, one.pw_dir, one.pw_shell);
    return n > 0 && (size_t)n < cap ? (uint32_t)n : 0;
}

/// The number of this computer, which is not that of its disk. 0 when the system does not say it.
uint32_t bq_computer(uint8_t *out, size_t cap) {
    uuid_t id;
    uuid_string_t text;
    struct timespec soon = {.tv_sec = 1};
    if (cap < sizeof text || gethostuuid(id, &soon) != 0) return 0;
    uuid_unparse_lower(id, text);
    memcpy(out, text, sizeof text);
    return sizeof text - 1;
}

/// The locale of the settings of this user, as LANG has it. 0 when there is none, or the system has no files for it.
/// CoreFoundation is loaded only here, because it makes every start slower.
uint32_t bq_language(uint8_t *out, size_t cap) {
    void *lib = dlopen("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation", RTLD_LAZY);
    if (!lib) return 0;
    __typeof__(&CFLocaleCopyCurrent) current = dlsym(lib, "CFLocaleCopyCurrent");
    __typeof__(&CFLocaleGetValue) value = dlsym(lib, "CFLocaleGetValue");
    __typeof__(&CFStringGetCString) text = dlsym(lib, "CFStringGetCString");
    __typeof__(&CFRelease) release = dlsym(lib, "CFRelease");
    const CFLocaleKey *language = dlsym(lib, "kCFLocaleLanguageCode"), *region = dlsym(lib, "kCFLocaleCountryCode");
    if (!current || !value || !text || !release || !language || !region) return 0;
    CFLocaleRef locale = current();
    if (!locale) return 0;
    CFStringRef first = value(locale, *language), second = value(locale, *region);
    char a[16], b[16];
    int n = 0;
    if (first && second && text(first, a, sizeof a, kCFStringEncodingUTF8) && text(second, b, sizeof b, kCFStringEncodingUTF8))
        n = snprintf((char *)out, cap, "%s_%s.UTF-8", a, b);
    release(locale);
    if (n <= 0 || (size_t)n >= cap) return 0;
    locale_t files = newlocale(LC_CTYPE_MASK, (char *)out, NULL);
    if (!files) return 0;
    freelocale(files);
    return (uint32_t)n;
}
#endif
