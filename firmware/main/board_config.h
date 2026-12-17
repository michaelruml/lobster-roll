/*
 * Robolobster board configuration: the Waveshare ESP32-S3-Zero in the LH AIO holder, driving two
 * 28BYJ-48 steppers (5 V) through two ULN2003 boards.
 *
 * Source: the Robolobster hardware fact sheet for the firmware ("LH-AIO", 2026-12-16), cited below
 * by section. Nothing has been built yet, so no value here comes from a bench test. "measured"
 * means read from the model or the assembly PDF; "est." means a hand calculation or a guess.
 *
 * Orientation (LH-AIO §4), seen from the front (the tray and USB-C side):
 *   - Forward is the film moving left to right (+x), away from the entry side. Film is fed in from
 *     the left.
 *   - The first section is the left one, where the film enters; the second is the right one.
 *   - Each motor drives the nip on its own side: the left motor the left (first) nip, the right
 *     motor the right (second) nip (measured). The nips are 203.0 mm apart.
 *   - For forward travel both drive rollers turn clockwise seen from above (calculated from the
 *     model). Each motor hangs shaft-down, so its shaft turns counter-clockwise seen facing the
 *     shaft end. Both motors are the same part, not mirrored, so both turn the same way.
 *
 * What is NOT known yet (LH-AIO §1, §4, §9): the GPIO-to-IN order inside each group and which
 * coil sequence turns each shaft the forward way. Both are compile-time constants below, set at
 * bench bring-up (phase 11). Until then BOARD_PINMAP_VERIFIED is 0 and the firmware reports
 * "unverified" and refuses every motion command with NOT_CONFIGURED (protocol/SPEC.md §3.1):
 * a wrong coil sequence would buzz the motor or turn it backwards.
 *
 * The film mm per step of each nip is NOT here: it is calibration (about 102.2 half-steps per mm,
 * est., LH-AIO §3), held per nip in NVS (components/config) and never hard-coded.
 */
#pragma once

#include "sdkconfig.h"

/* 1 once the pin order and directions below have been checked on the bench. Follows the Kconfig
 * option CONFIG_ROBOLOBSTER_PINMAP_VERIFIED (default n). sdkconfig.uart (QEMU) and sdkconfig.wokwi
 * (Wokwi) set it for emulation; sdkconfig.product may set it only in phase 11. */
#ifdef CONFIG_ROBOLOBSTER_PINMAP_VERIFIED
#define BOARD_PINMAP_VERIFIED 1
#else
#define BOARD_PINMAP_VERIFIED 0
#endif

/* The two film transport sections (nips). Index 0 is the first (left, entry) section. */
#define BOARD_NIP_FIRST 0  /* left section, left motor, film enters here */
#define BOARD_NIP_SECOND 1 /* right section, right motor */
#define BOARD_NIP_COUNT 2

/* Driver inputs of the left (first) nip's ULN2003: GPIO 1, 2, 4, 5 (measured, LH-AIO §1).
 * The order IN1..IN4 is a guess (est.): GPIO 1->IN1, 2->IN2, 4->IN3, 5->IN4. Set at bench bring-up. */
#define BOARD_FIRST_NIP_GPIO_IN1 1
#define BOARD_FIRST_NIP_GPIO_IN2 2
#define BOARD_FIRST_NIP_GPIO_IN3 4
#define BOARD_FIRST_NIP_GPIO_IN4 5

/* Driver inputs of the right (second) nip's ULN2003: GPIO 10, 11, 12, 13 (measured, LH-AIO §1).
 * The order IN1..IN4 is a guess (est.): GPIO 10->IN1 ... 13->IN4. Set at bench bring-up. */
#define BOARD_SECOND_NIP_GPIO_IN1 10
#define BOARD_SECOND_NIP_GPIO_IN2 11
#define BOARD_SECOND_NIP_GPIO_IN3 12
#define BOARD_SECOND_NIP_GPIO_IN4 13

/* Coil direction per motor (unknown, LH-AIO §4). 0: running the half-step sequence IN1 -> IN4
 * moves the film forward, i.e. turns that drive roller clockwise seen from above (the shaft
 * counter-clockwise seen facing its end). 1: the sequence runs the other way. Set at bench bring-up. */
#define BOARD_FIRST_NIP_DIR_INVERT 0
#define BOARD_SECOND_NIP_DIR_INVERT 0

/* The same facts as tables indexed by BOARD_NIP_FIRST / BOARD_NIP_SECOND, pins in IN1..IN4 order. */
#define BOARD_NIP_GPIOS                                                                            \
    {                                                                                              \
        {BOARD_FIRST_NIP_GPIO_IN1, BOARD_FIRST_NIP_GPIO_IN2, BOARD_FIRST_NIP_GPIO_IN3,             \
         BOARD_FIRST_NIP_GPIO_IN4},                                                                \
        {BOARD_SECOND_NIP_GPIO_IN1, BOARD_SECOND_NIP_GPIO_IN2, BOARD_SECOND_NIP_GPIO_IN3,          \
         BOARD_SECOND_NIP_GPIO_IN4},                                                               \
    }
#define BOARD_NIP_DIR_INVERT {BOARD_FIRST_NIP_DIR_INVERT, BOARD_SECOND_NIP_DIR_INVERT}

/* Drive mode: half-step (components/stepper), about 0.0098 mm of film per half-step (calculated,
 * LH-AIO §3, §6). Coils off in every state except MOVING and STOPPING, within 50 ms (est.) of the
 * last step; both motors energised draw about 0.4 A (est., LH-AIO §1). */
