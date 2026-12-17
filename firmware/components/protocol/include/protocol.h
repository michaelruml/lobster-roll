/*
 * Robolobster protocol v1.0 (protocol/SPEC.md): NDJSON requests, replies and events, parsed and
 * built with cJSON. Pure C, no ESP-IDF; the transport hands it complete lines.
 *
 * The protocol is film-level only: no message names or addresses a motor or a nip.
 */
#pragma once

#ifdef __cplusplus
extern "C" {
#endif

#define PROTO_VERSION "1.0"
#define PROTO_DEVICE_NAME "Robolobster" /* hello.device and the USB product string */
#define PROTO_LINE_MAX 512              /* bytes per line, including the \n (SPEC §1) */

/* SPEC §10 */
typedef enum {
    PROTO_STATE_IDLE,
    PROTO_STATE_MOVING,
    PROTO_STATE_STOPPING,
    PROTO_STATE_ESTOP,
    PROTO_STATE_FAULT,
} proto_state_t;

/* SPEC §7 */
typedef enum {
    PROTO_ERR_NONE = 0,
    PROTO_ERR_BUSY,
    PROTO_ERR_BAD_ARG,
    PROTO_ERR_LIMIT,
    PROTO_ERR_ESTOP,
    PROTO_ERR_FAULT,
    PROTO_ERR_UNKNOWN_CMD,
    PROTO_ERR_PROTO_VERSION,
    PROTO_ERR_LINE_TOO_LONG,
    PROTO_ERR_TIMEOUT,
    PROTO_ERR_NOT_CONFIGURED,
    PROTO_ERR_HOST_TIMEOUT,
} proto_err_t;

static inline const char *proto_state_name(proto_state_t state)
{
    switch (state) {
    case PROTO_STATE_IDLE: return "IDLE";
    case PROTO_STATE_MOVING: return "MOVING";
    case PROTO_STATE_STOPPING: return "STOPPING";
    case PROTO_STATE_ESTOP: return "ESTOP";
    case PROTO_STATE_FAULT: return "FAULT";
    }
    return "?";
}

static inline const char *proto_err_name(proto_err_t err)
{
    switch (err) {
    case PROTO_ERR_NONE: return NULL;
    case PROTO_ERR_BUSY: return "BUSY";
    case PROTO_ERR_BAD_ARG: return "BAD_ARG";
    case PROTO_ERR_LIMIT: return "LIMIT";
    case PROTO_ERR_ESTOP: return "ESTOP";
    case PROTO_ERR_FAULT: return "FAULT";
    case PROTO_ERR_UNKNOWN_CMD: return "UNKNOWN_CMD";
    case PROTO_ERR_PROTO_VERSION: return "PROTO_VERSION";
    case PROTO_ERR_LINE_TOO_LONG: return "LINE_TOO_LONG";
    case PROTO_ERR_TIMEOUT: return "TIMEOUT";
    case PROTO_ERR_NOT_CONFIGURED: return "NOT_CONFIGURED";
    case PROTO_ERR_HOST_TIMEOUT: return "HOST_TIMEOUT";
    }
    return "?";
}

#ifdef __cplusplus
}
#endif
