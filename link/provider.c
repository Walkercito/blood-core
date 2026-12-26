#include <stdlib.h>

#include <openssl/bio.h>
#include <openssl/core_dispatch.h>
#include <openssl/core_names.h>

#define PROPERTIES "provider=default"
#define ED25519_AS(direction) PROPERTIES ",fips=yes," direction "=der,structure=SubjectPublicKeyInfo"
#define ALGORITHM(names, table) {names, PROPERTIES, table, NULL}
#define END {NULL, NULL, NULL, NULL}

typedef struct prov_ctx_st PROV_CTX;
typedef struct ec_method_st EC_METHOD;

/// As in crypto/provider_local.h of the pinned OpenSSL.
typedef struct {
    char *name;
    char *path;
    OSSL_provider_init_fn *init;
    void *parameters;
    unsigned int is_fallback : 1;
} OSSL_PROVIDER_INFO;

int ossl_prov_bio_from_dispatch(const OSSL_DISPATCH *in);
int ossl_prov_seeding_from_dispatch(const OSSL_DISPATCH *in);
PROV_CTX *ossl_prov_ctx_new(void);
void ossl_prov_ctx_free(PROV_CTX *ctx);
void ossl_prov_ctx_set0_libctx(PROV_CTX *ctx, OSSL_LIB_CTX *libctx);
void ossl_prov_ctx_set0_handle(PROV_CTX *ctx, const OSSL_CORE_HANDLE *handle);
void ossl_prov_ctx_set0_core_bio_method(PROV_CTX *ctx, BIO_METHOD *method);
void ossl_prov_ctx_set0_core_get_params(PROV_CTX *ctx, OSSL_FUNC_core_get_params_fn *get);
BIO_METHOD *ossl_prov_ctx_get0_core_bio_method(PROV_CTX *ctx);
BIO_METHOD *ossl_bio_prov_init_bio_method(void);
OSSL_FUNC_provider_get_capabilities_fn ossl_prov_get_capabilities;

extern const OSSL_DISPATCH ossl_sha256_functions[], ossl_sha384_functions[], ossl_sha512_functions[],
    ossl_sha3_256_functions[], ossl_sha3_512_functions[], ossl_shake_128_functions[], ossl_shake_256_functions[],
    ossl_aes256ecb_functions[], ossl_aes128ecb_functions[], ossl_aes256ctr_functions[], ossl_aes256cbc_functions[],
    ossl_aes256gcm_functions[], ossl_aes128gcm_functions[], ossl_chacha20_functions[],
    ossl_chacha20_ossl_poly1305_functions[], ossl_hmac_functions[], ossl_kdf_hkdf_functions[],
    ossl_kdf_tls1_3_kdf_functions[], ossl_drbg_ctr_functions[], ossl_seed_src_functions[],
    ossl_x25519_keyexch_functions[], ossl_ed25519_signature_functions[], ossl_ecdsa_signature_functions[],
    ossl_mlx_kem_asym_kem_functions[], ossl_ml_kem_asym_kem_functions[], ossl_x25519_keymgmt_functions[],
    ossl_ed25519_keymgmt_functions[], ossl_ml_kem_768_keymgmt_functions[], ossl_mlx_x25519_kem_kmgmt_functions[],
    ossl_ed25519_to_SubjectPublicKeyInfo_der_encoder_functions[],
    ossl_SubjectPublicKeyInfo_der_to_ed25519_decoder_functions[];

static const OSSL_ALGORITHM digests[] = {
    ALGORITHM("SHA2-256:SHA-256:SHA256:2.16.840.1.101.3.4.2.1", ossl_sha256_functions),
    ALGORITHM("SHA2-384:SHA-384:SHA384:2.16.840.1.101.3.4.2.2", ossl_sha384_functions),
    ALGORITHM("SHA2-512:SHA-512:SHA512:2.16.840.1.101.3.4.2.3", ossl_sha512_functions),
    ALGORITHM("SHA3-256:2.16.840.1.101.3.4.2.8", ossl_sha3_256_functions),
    ALGORITHM("SHA3-512:2.16.840.1.101.3.4.2.10", ossl_sha3_512_functions),
    ALGORITHM("SHAKE-128:SHAKE128:2.16.840.1.101.3.4.2.11", ossl_shake_128_functions),
    ALGORITHM("SHAKE-256:SHAKE256:2.16.840.1.101.3.4.2.12", ossl_shake_256_functions),
    END,
};
static const OSSL_ALGORITHM ciphers[] = {
    ALGORITHM("AES-256-GCM:id-aes256-GCM:2.16.840.1.101.3.4.1.46", ossl_aes256gcm_functions),
    ALGORITHM("AES-128-GCM:id-aes128-GCM:2.16.840.1.101.3.4.1.6", ossl_aes128gcm_functions),
    ALGORITHM("ChaCha20-Poly1305", ossl_chacha20_ossl_poly1305_functions),
    ALGORITHM("AES-256-ECB:2.16.840.1.101.3.4.1.41", ossl_aes256ecb_functions),
    ALGORITHM("AES-128-ECB:2.16.840.1.101.3.4.1.1", ossl_aes128ecb_functions),
    ALGORITHM("ChaCha20", ossl_chacha20_functions),
    /// Only for SSL_CTX_new, which wants it for tickets. The link gives none.
    ALGORITHM("AES-256-CBC:AES256:2.16.840.1.101.3.4.1.42", ossl_aes256cbc_functions),
    ALGORITHM("AES-256-CTR", ossl_aes256ctr_functions),
    END,
};
static const OSSL_ALGORITHM macs[] = {ALGORITHM("HMAC", ossl_hmac_functions), END};
static const OSSL_ALGORITHM kdfs[] = {
    ALGORITHM("HKDF", ossl_kdf_hkdf_functions),
    ALGORITHM("TLS13-KDF", ossl_kdf_tls1_3_kdf_functions),
    END,
};
static const OSSL_ALGORITHM rands[] = {
    ALGORITHM("CTR-DRBG", ossl_drbg_ctr_functions),
    ALGORITHM("SEED-SRC", ossl_seed_src_functions),
    END,
};
static const OSSL_ALGORITHM exchanges[] = {ALGORITHM("X25519:1.3.101.110", ossl_x25519_keyexch_functions), END};
static const OSSL_ALGORITHM signatures[] = {
    ALGORITHM("ED25519:1.3.101.112", ossl_ed25519_signature_functions),
    /// libssl takes Ed25519 only when it finds ECDSA. Without EC keys nothing can use it.
    ALGORITHM("ECDSA", ossl_ecdsa_signature_functions),
    END,
};
static const OSSL_ALGORITHM kems[] = {
    ALGORITHM("X25519MLKEM768", ossl_mlx_kem_asym_kem_functions),
    ALGORITHM("ML-KEM-768:MLKEM768:id-alg-ml-kem-768:2.16.840.1.101.3.4.4.2", ossl_ml_kem_asym_kem_functions),
    END,
};
static const OSSL_ALGORITHM keys[] = {
    ALGORITHM("X25519:1.3.101.110", ossl_x25519_keymgmt_functions),
    ALGORITHM("ED25519:1.3.101.112", ossl_ed25519_keymgmt_functions),
    ALGORITHM("ML-KEM-768:MLKEM768:id-alg-ml-kem-768:2.16.840.1.101.3.4.4.2", ossl_ml_kem_768_keymgmt_functions),
    ALGORITHM("X25519MLKEM768", ossl_mlx_x25519_kem_kmgmt_functions),
    END,
};
static const OSSL_ALGORITHM encoders[] = {
    {"ED25519", ED25519_AS("output"), ossl_ed25519_to_SubjectPublicKeyInfo_der_encoder_functions, NULL},
    END,
};
static const OSSL_ALGORITHM decoders[] = {
    {"ED25519", ED25519_AS("input"), ossl_SubjectPublicKeyInfo_der_to_ed25519_decoder_functions, NULL},
    END,
};

static const OSSL_ALGORITHM *query(void *ctx, int operation, int *no_cache) {
    (void)ctx;
    *no_cache = 0;
    switch (operation) {
    case OSSL_OP_DIGEST: return digests;
    case OSSL_OP_CIPHER: return ciphers;
    case OSSL_OP_MAC: return macs;
    case OSSL_OP_KDF: return kdfs;
    case OSSL_OP_RAND: return rands;
    case OSSL_OP_KEYMGMT: return keys;
    case OSSL_OP_KEYEXCH: return exchanges;
    case OSSL_OP_SIGNATURE: return signatures;
    case OSSL_OP_KEM: return kems;
    case OSSL_OP_ENCODER: return encoders;
    case OSSL_OP_DECODER: return decoders;
    default: return NULL;
    }
}

static void teardown(void *ctx) {
    BIO_meth_free(ossl_prov_ctx_get0_core_bio_method(ctx));
    ossl_prov_ctx_free(ctx);
}

static const OSSL_DISPATCH provider[] = {
    {OSSL_FUNC_PROVIDER_TEARDOWN, (void (*)(void))teardown},
    {OSSL_FUNC_PROVIDER_QUERY_OPERATION, (void (*)(void))query},
    {OSSL_FUNC_PROVIDER_GET_CAPABILITIES, (void (*)(void))ossl_prov_get_capabilities},
    OSSL_DISPATCH_END,
};

static int init(const OSSL_CORE_HANDLE *handle, const OSSL_DISPATCH *in, const OSSL_DISPATCH **out, void **result) {
    OSSL_FUNC_core_get_libctx_fn *get_libctx = NULL;
    OSSL_FUNC_core_get_params_fn *get_params = NULL;
    if (!ossl_prov_bio_from_dispatch(in) || !ossl_prov_seeding_from_dispatch(in)) return 0;
    for (; in->function_id != 0; in++) {
        if (in->function_id == OSSL_FUNC_CORE_GET_PARAMS) get_params = OSSL_FUNC_core_get_params(in);
        if (in->function_id == OSSL_FUNC_CORE_GET_LIBCTX) get_libctx = OSSL_FUNC_core_get_libctx(in);
    }
    PROV_CTX *ctx = get_libctx ? ossl_prov_ctx_new() : NULL;
    BIO_METHOD *method = ctx ? ossl_bio_prov_init_bio_method() : NULL;
    if (!method) {
        ossl_prov_ctx_free(ctx);
        return 0;
    }
    ossl_prov_ctx_set0_libctx(ctx, (OSSL_LIB_CTX *)get_libctx(handle));
    ossl_prov_ctx_set0_handle(ctx, handle);
    ossl_prov_ctx_set0_core_bio_method(ctx, method);
    ossl_prov_ctx_set0_core_get_params(ctx, get_params);
    *result = ctx;
    *out = provider;
    return 1;
}

/// These names replace whole files of libcrypto, so that only what the link uses gets into the program.
const OSSL_PROVIDER_INFO ossl_predefined_providers[] = {
    {"default", NULL, init, NULL, 1},
    {NULL, NULL, NULL, NULL, 0},
};

/// AES-GCM keeps its AVX2 code: the AVX-512 code is 0.7 MB for 5 % more speed on the network.
int ossl_vaes_vpclmulqdq_capable(void) {
    return 0;
}
#define NEVER_CALLED(name) void name(void) { abort(); }
NEVER_CALLED(ossl_aes_gcm_init_avx512)
NEVER_CALLED(ossl_aes_gcm_setiv_avx512)
NEVER_CALLED(ossl_aes_gcm_update_aad_avx512)
NEVER_CALLED(ossl_aes_gcm_encrypt_avx512)
NEVER_CALLED(ossl_aes_gcm_decrypt_avx512)
NEVER_CALLED(ossl_aes_gcm_finalize_avx512)
NEVER_CALLED(ossl_gcm_gmult_avx512)

/// P-256 without its own tables: nothing here has such keys.
const EC_METHOD *EC_GFp_mont_method(void);
const EC_METHOD *EC_GFp_nistz256_method(void) {
    return EC_GFp_mont_method();
}
NEVER_CALLED(EC_nistz256_pre_comp_dup)
NEVER_CALLED(EC_nistz256_pre_comp_free)
