/*
 * Hardware abstraction: the eight ULN2003 driver inputs and the high-priority step timer.
 *
 * The board facts (which GPIOs, in which IN order) come from main/board_config.h and are passed in
 * by the caller, so this component knows nothing about the LH AIO board.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

#define HAL_NIP_COUNT 2
#define HAL_COILS_PER_NIP 4

/* Configure the driver inputs of both nips as outputs and drive all of them low (coils off).
 * gpios[nip][0..3] are the pins wired to IN1..IN4. Call first thing at boot. */
esp_err_t hal_coils_init(const int gpios[HAL_NIP_COUNT][HAL_COILS_PER_NIP]);

/* Set one nip's four driver inputs: bit 0 = IN1 ... bit 3 = IN4, 1 = energised. ISR-safe. */
void hal_coils_write(int nip, uint8_t pattern);

/* Drive all eight inputs low. ISR-safe. */
void hal_coils_all_off(void);

/* The step timer: calls cb(arg) from the timer interrupt every period_us microseconds until
 * hal_step_timer_stop(). The callback must be short and ISR-safe. Returns true if a higher-priority
 * task was woken, as a gptimer callback does. */
typedef bool (*hal_step_cb_t)(void *arg);

esp_err_t hal_step_timer_init(hal_step_cb_t cb, void *arg);
esp_err_t hal_step_timer_start(uint32_t period_us);
esp_err_t hal_step_timer_stop(void);

#ifdef __cplusplus
}
#endif
