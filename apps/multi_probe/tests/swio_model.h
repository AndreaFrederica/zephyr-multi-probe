/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_SWIO_MODEL_H
#define MULTI_PROBE_SWIO_MODEL_H

#include <stdbool.h>
#include <stdint.h>

#define RELOAD 144000U
#define ticks        swio_model_ticks
#define high         swio_model_high
#define sink         swio_model_sink
#define release_line swio_model_release
#define drive        swio_model_drive
uint32_t swio_model_ticks(void);
bool swio_model_high(void);
void swio_model_sink(void);
void swio_model_release(void);
void swio_model_drive(bool enable);
void swio_model_fault(uint8_t fault);
uint32_t swio_model_count(void);

#endif
