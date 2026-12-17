/*
 * A host stand-in for the parts of Wokwi's Chips API (wokwi-api.h, downloaded by
 * `wokwi-cli chip compile`) that the custom chips in firmware/wokwi/chips/ use. Same names and
 * types; the test that includes this header implements the functions (test_uln2003_chip.c).
 */
#ifndef WOKWI_API_H
#define WOKWI_API_H

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

/* POSIX has its own timer_t; keep Wokwi's apart from it. */
#define timer_t wokwi_timer_t

enum pin_value { LOW = 0, HIGH = 1 };

enum pin_mode {
    INPUT = 0,
    OUTPUT = 1,
    INPUT_PULLUP = 2,
    INPUT_PULLDOWN = 3,
    ANALOG = 4,
    OUTPUT_LOW = 16,
    OUTPUT_HIGH = 17,
};

enum edge { RISING = 1, FALLING = 2, BOTH = 3 };

typedef int32_t pin_t;
#define NO_PIN ((pin_t)-1)

typedef struct {
    void *user_data;
    uint32_t edge;
    void (*pin_change)(void *user_data, pin_t pin, uint32_t value);
} pin_watch_config_t;

typedef uint32_t string_t;
#define STRING_NULL 0

typedef struct {
    void *user_data;
    void (*callback)(void *user_data);
    uint32_t reserved[8];
} timer_config_t;

typedef uint32_t timer_t;

void chip_init(void);

pin_t pin_init(const char *name, uint32_t mode);
uint32_t pin_read(pin_t pin);
bool pin_watch(pin_t pin, const pin_watch_config_t *config);

uint32_t attr_init(const char *name, uint32_t default_value);
uint32_t attr_init_float(const char *name, float default_value);
uint32_t attr_read(uint32_t attr_id);
float attr_read_float(uint32_t attr_id);
string_t attr_string_init(const char *name);
uint32_t string_get_length(string_t string);
uint32_t string_read(string_t string, char *buf, uint32_t buffer_size);

timer_t timer_init(const timer_config_t *config);
void timer_start(const timer_t timer, uint32_t micros, bool repeat);

uint64_t get_sim_nanos(void);

#endif /* WOKWI_API_H */
