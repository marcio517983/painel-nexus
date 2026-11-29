#pragma once
#include <stdint.h>
// TLS allocates several buffers; total reserve and largest block are different.
// This is a preflight guard, not a guarantee that the handshake will succeed.
constexpr uint32_t CLOUD_FREE_RESERVE=85000, CLOUD_LARGEST_RESERVE=24576;
constexpr bool cloudMemoryReady(uint32_t freeBytes,uint32_t largestBlock){
 return freeBytes>=CLOUD_FREE_RESERVE&&largestBlock>=CLOUD_LARGEST_RESERVE;
}

// The reported largest block is not a promise: Wi-Fi tasks can allocate between
// measurement and malloc. An observed maxBlock of ~42 KB still failed a ~40 KB
// allocation (ArduinoJson capacity=0). Keep substantial headroom, and cap at
// 24 KiB for the currently supported <=22 KiB serialized configuration.
constexpr uint32_t CLOUD_JSON_MAX=24576, CLOUD_JSON_HEADROOM=8192;
constexpr uint32_t cloudResponseCapacity(uint32_t largestBlock){
 if(largestBlock<=CLOUD_JSON_HEADROOM+8192)return 0;
 const uint32_t available=largestBlock-CLOUD_JSON_HEADROOM;
 return available<CLOUD_JSON_MAX?available:CLOUD_JSON_MAX;
}
