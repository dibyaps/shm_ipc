# High-Performance Zero-Copy IPC Engine

[![CI Multi-Distro Build & Test](https://github.com/dibyaps/shm_ipc/actions/workflows/ci.yml/badge.svg)](https://github.com/dibyaps/shm_ipc/actions/workflows/ci.yml)
![Language](https://img.shields.io/badge/Language-C%2B%2B20-blue.svg)
![OS](https://img.shields.io/badge/OS-Rocky%20Linux%209%20%7C%20Ubuntu-orange.svg)
[![Dashboard](https://img.shields.io/badge/Dashboard-Live%20Report-brightgreen.svg)](https://dibyaps.github.io/shm_ipc/)

A low-latency, lock-free **Single-Producer Single-Consumer (SPSC)** Inter-Process Communication (IPC) middleware engine implemented in modern **C++20** for Linux.


---

## Performance Highlights

### 1. Cross-Core Ping-Pong RTT Latency (`make bench-rtt`)
Measured across two pinned CPU cores (`Core 0 ↔ Core 1` via `pthread_setaffinity_np`) over dual zero-copy `ipc::Producer`/`ipc::Consumer` channels (500,000 RTTs, 64B `Slot`, Intel Core Ultra 7 155H, Rocky Linux 10.2, GCC 14.3.1 `-O3`):

| Percentile | Full Round-Trip (RTT) | One-Way IPC (`RTT / 2`) | Notes |
| :--- | :---: | :---: | :--- |
| **Min** | 170.0 ns | **85.0 ns** | Best-case cross-core cache transfer |
| **p50 (Median)** | 420.0 ns | **210.0 ns** | Typical cross-core MESI coherency latency |
| **p90** | 633.0 ns | **316.5 ns** | Consistent sub-microsecond transfer |
| **p99** | 814.0 ns | **407.0 ns** | Bounded tail under normal scheduling |
| **p99.9** | 44,344.0 ns | 22,172.0 ns | OS scheduler / container preemption tail |

### 2. Saturation Throughput (`make bench`)
Tested across 10,000,000 iterations (52-byte payload, 1,024-slot ring) on local container and automated multi-distro CI runners:

| Environment / Metric | Single-Copy (`memcpy`) | True Zero-Copy (`reserve`/`commit`) | Speedup |
| :--- | :--- | :--- | :--- |
| **Peak Throughput (x86_64)** | 143.25 Million msg/sec | **416.62 Million msg/sec** | **~2.9x faster** |
| **Peak Loopback Latency** | 7.0 nanoseconds | **2.4 nanoseconds** | **~66% lower latency** |
| **Local Container (Rocky 10.2)** | 48.06 M msg/sec (20.8 ns) | **162.44 M msg/sec (6.2 ns)** | **~3.4x faster** |
| **Rocky Linux 9 (CI Runner)** | 114.65 M msg/sec (8.7 ns) | **171.78 M msg/sec (5.8 ns)** | **~1.5x faster** |
| **Ubuntu 24.04 (CI Runner)** | 69.38 M msg/sec (14.4 ns) | **113.42 M msg/sec (8.8 ns)** | **~1.6x faster** |
| **Idle CPU Utilization** | 0.0% (Futex sleep) | 0.0% (Futex sleep) | Zero core starvation |
| **Data Integrity** | 0% loss (500k stress) | 0% loss (500k stress) | Strict acquire/release |

> Live interactive HTML test & benchmark dashboard: [dibyaps.github.io/shm_ipc](https://dibyaps.github.io/shm_ipc/)

---

## Architectural Features

```mermaid
flowchart LR
    subgraph P["Producer Process (Core 0)"]
        P_API["ipc::Producer\nreserve() / commit()\ntry_send() / send()"]
    end

    subgraph SHM["POSIX Shared Memory (/dev/shm) — 65,728 Bytes"]
        direction TB
        subgraph HDR["IPCHeader (192B, Cache-Line Isolated)"]
            CL0["Cache Line 0 (64B)\natomic write_index + cached_read_index"]
            CL1["Cache Line 1 (64B)\natomic read_index + cached_write_index"]
            CL2["Cache Line 2 (64B)\natomic futex_word (0=Awake, 1=Sleeping)"]
        end
        subgraph RING["Slot Ring (1024 x 64B Cache-Aligned Slots)"]
            S0["Slot 0: seq(8B) | len(4B) | payload(52B)"]
            SN["Slot 1..1023: seq(8B) | len(4B) | payload(52B)"]
        end
    end

    subgraph C["Consumer Process (Core 1)"]
        C_API["ipc::Consumer\npeek() / commit()\ntry_receive() / receive()"]
    end

    P_API -->|"store(release)"| CL0
    P_API -->|"in-place write (0-copy)"| RING
    CL1 -.->|"acquire on full"| P_API
    CL2 <-->|"SYS_futex WAIT / WAKE"| C_API
    RING -->|"in-place peek (0-copy)"| C_API
    C_API -->|"store(release)"| CL1
    CL0 -.->|"acquire on empty"| C_API
```

#### Memory Layout (`IPCHeader` 192B + `Slot` 64B)

| Offset | Cache Line | Struct / Field | Size | Owner / Purpose |
| :--- | :---: | :--- | :---: | :--- |
| `0x00` | **CL 0** (64B) | `write_index` + `cached_read_index` + pad | 64B | Producer-owned cache line (`alignas(64)`) |
| `0x40` | **CL 1** (64B) | `read_index` + `cached_write_index` + pad | 64B | Consumer-owned cache line (`alignas(64)`) |
| `0x80` | **CL 2** (64B) | `futex_word` + pad | 64B | Sleep/wake state (`0` = Awake, `1` = Sleeping) |
| `0xC0+` | **CL 3..1026** | `Slot[0..1023]` (`seq` 8B \| `len` 4B \| `payload` 52B) | 64B × 1024 | Data ring (`65,536 B` total payload ring) |

### 1. Two-Phase In-Place Zero-Copy API
* Eliminates intermediate `memcpy` calls.
* **Producer:** `reserve()` returns a direct `Slot*` pointer into shared memory so data is constructed in-place; `commit()` publishes the write via `memory_order_release`.
* **Consumer:** `peek()` returns a direct `const Slot*` to inspect fields directly in shared memory; `commit()` frees the slot.

### 2. Cache-Line Alignment & Zero False Sharing
* Uses `alignas(64)` to place producer atomic indices (`write_index`), consumer atomic indices (`read_index`), and synchronization variables (`futex_word`) onto completely isolated CPU cache lines.
* Prevents cache-invalidation ping-pong across CPU L1/L2 caches under the MESI protocol.

### 3. C++20 Memory Model (Acquire-Release Semantics)
* Implements a lock-free ring buffer without `std::mutex` or heavy full-memory barriers (`mfence`).
* Uses `std::memory_order_release` when publishing slot updates and `std::memory_order_acquire` when consuming slot indices, ensuring memory visibility invariants at minimal CPU cycle cost.

### 4. Adaptive Hybrid-Futex Synchronization (Double-Checked Fast-Path)
* Avoids the standard trade-off between 100% CPU burn (pure spinning) and high context-switch latency (pure sleep).
* **Fast path:** Consumer spins for up to 2,000 iterations using portable `cpu_pause()` (`_mm_pause()` on x86_64, `yield` on ARM64) to catch micro-bursts in user space.
* **Slow path:** If the spin budget is exhausted, the consumer sets `futex_word = 1` (`seq_cst`), double-checks `try_read()`, and transitions into Linux `syscall(SYS_futex, ..., FUTEX_WAIT)` (0% CPU idle).
* **Zero-Bus-Lock Wake:** Producer checks `futex_word.load(relaxed) == 1` on the 99.999% streaming fast path (avoiding `LOCK XCHG` stalls) and only executes atomic `exchange(0, seq_cst)` + `SYS_futex(..., FUTEX_WAKE)` when the consumer is actually sleeping.

### 5. RAII Shared Memory, `O_EXCL` Safety & C++20 Lifetimes (`ipc::ShmRegion`)
* Encapsulates POSIX shared memory (`shm_open`, `ftruncate`, `mmap`, `munmap`, `close`, `shm_unlink`) in a move-only (`= delete` copy) RAII class.
* `ShmRegion::create()` enforces `O_CREAT | O_EXCL` to prevent a second producer from silently clobbering an active channel, with `create_or_replace()` for explicit stale-segment recovery after crashes.
* Compile-time `static_assert` guarantees (`std::atomic::is_always_lock_free`, `is_standard_layout_v`, `is_trivially_copyable_v`), placement `new` initialization, and consumer-side `std::launder` enforce strict C++20 object lifetimes across process boundaries.

---

## Directory Structure

```text
shm_ipc/
├── Makefile                    # Build configuration (-std=c++20 -O3 -Wall -Wextra -lrt)
├── README.md                   # Project documentation, architecture & benchmarks
├── plan.md                     # Roadmap and milestone tracker
├── .github/
│   └── workflows/ci.yml        # Multi-Distro CI (Rocky Linux 9 & Ubuntu 24.04)
├── include/
│   ├── ipc_layout.hpp          # Cache-aligned IPCHeader (192B) & Slot (64B)
│   ├── ring_buffer.hpp         # Lock-free SPSC queue with hybrid futex & zero-copy
│   ├── shm_region.hpp          # RAII POSIX shared memory lifecycle wrapper
│   ├── producer.hpp            # High-level Producer SDK
│   └── consumer.hpp            # High-level Consumer SDK
├── src/
│   ├── shm_writer.cpp          # Producer standalone application
│   └── shm_reader.cpp          # Consumer standalone application
├── tests/
│   ├── test_layout.cpp         # Memory alignment & struct size verifications
│   ├── test_shm_region.cpp     # RAII lifecycle, O_EXCL exclusivity & stale recovery tests
│   ├── test_ring_buffer.cpp    # Queue invariants, wrap-around & 500k thread stress
│   └── test_sdk.cpp            # SDK APIs, Zero-Copy, fork() IPC, futex & backpressure
├── benchmarks/
│   ├── bench_zerocopy.cpp      # 10M-iteration Single-Copy vs. Zero-Copy benchmark
│   ├── bench_producer_apis.cpp # Head-to-head Zero-Copy vs try_send() vs send()
│   └── bench_cross_core_rtt.cpp# Dual-queue pinned Core 0 <-> Core 1 RTT percentiles
└── scripts/
    ├── generate_report.py      # JUnit XML + benchmark parser & dashboard generator
    ├── report_template.html    # Interactive HTML/CSS/JS dashboard template
    └── test_metadata.json      # Per-test invariants & hardware mechanism metadata
```

---

## Quick Start & Usage

### Prerequisites
* Linux (Kernel 5.x+ / RHEL, Rocky Linux, Ubuntu, Debian)
* GCC 14+ or Clang 18+ (C++20 support)
* Google Test (`gtest-devel` on RHEL/Rocky, `libgtest-dev` on Ubuntu)

### Build All Targets
```bash
make clean && make all          # Release (-O3 -g -DNDEBUG)
make BUILD=debug test           # Debug (-Og -g -DDEBUG)
make BUILD=asan test            # Address/UndefinedBehaviorSanitizer
```

### Running the Automated Google Test Suite (25 Tests)
```bash
make test
```
*Generates JUnit XML (`reports/test_report.xml`), terminal logs (`reports/test_run.log`), and the interactive HTML dashboard (`reports/index.html`).*

### Running the Performance Benchmarks
```bash
make bench          # 10M-msg Single-Copy vs Zero-Copy loopback throughput
make bench-rtt      # Pinned Core 0 <-> Core 1 Ping-Pong RTT percentiles
make bench-apis     # Producer SDK APIs comparison (reserve/commit vs try_send vs send)
```

### Running the Standalone Cross-Process Demo

Open two terminal windows:

#### Terminal 1: Launch the Producer
```bash
taskset -c 1 ./build/writer
```

#### Terminal 2: Launch the Consumer
```bash
taskset -c 2 ./build/reader
```
*Press Enter in Terminal 1 to stream 1,000,000 messages across processes.*

---

## Using the SDK in External Applications

### 1. True Zero-Copy (Fastest — 0 `memcpy` Overhead)
```cpp
#include "include/producer.hpp"

ipc::Producer producer("/telemetry_bus");

// Phase 1: Reserve direct pointer in shared memory (NO copy!)
Slot* slot = producer.reserve();
if (slot) {
    // Write data directly into shared memory fields
    slot->len = 16;
    std::memcpy(slot->payload, "STORAGE_BLOCK_4K", 16);

    // Phase 2: Publish atomically to consumer (seq_ advances only on commit)
    producer.commit();
}
```

```cpp
#include "include/consumer.hpp"

ipc::Consumer consumer("/telemetry_bus");

// Phase 1: Inspect data directly in shared memory (NO copy to stack!)
const Slot* slot = consumer.peek();
if (slot) {
    process_data(slot->payload, slot->len);

    // Phase 2: Advance read index and release slot
    consumer.commit();
}
```

### 2. Non-Blocking & Blocking Value-Copy APIs
```cpp
// Non-blocking fail-fast (returns false immediately when full):
if (!producer.try_send(my_data, sizeof(my_data))) {
    // Handle backpressure / drop stale frame
}

// Blocking guaranteed delivery (spins with cpu_pause() until space frees):
producer.send(my_data, sizeof(my_data));

// Consumer (non-blocking vs adaptive spin-then-futex blocking):
Slot slot;
if (consumer.receive(slot)) {
    // Process slot
}
```
