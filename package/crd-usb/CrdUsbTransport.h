// SPDX-License-Identifier: MIT
#pragma once

#include <IOKit/IOReturn.h>
#include <stdint.h>

bool crdUsbStart(const char **reason);
bool crdUsbRootRange(uint64_t *first, uint64_t *last, const char **reason);
IOReturn crdUsbRead4k(uint8_t lun, uint64_t lba, uint32_t blocks, void *buffer);
bool crdUsbLogOpen(uint64_t lba, uint32_t blocks, const uint8_t identity[16]);
bool crdUsbLogLock(bool panic);
void crdUsbLogUnlock(bool panic);
bool crdUsbLogRead(uint32_t block, uint8_t *bytes, uint32_t count);
bool crdUsbLogWrite(uint32_t block, const uint8_t *bytes, uint32_t count);
bool crdUsbLogSync();
void crdSampleReport();
