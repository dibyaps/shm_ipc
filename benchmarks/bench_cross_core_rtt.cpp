#include "../include/producer.hpp"
#include "../include/consumer.hpp"
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <numeric>
#include <pthread.h>
#include <sched.h>
#include <string>
#include <sys/utsname.h>
#include <thread>
#include <unistd.h>
#include <vector>

static bool pin_thread_to_core(int core_id) {
    cpu_set_t cpuset;
    CPU_ZERO(&cpuset);
    CPU_SET(core_id, &cpuset);
    return pthread_setaffinity_np(pthread_self(), sizeof(cpu_set_t), &cpuset) == 0;
}

static void print_system_info(int core_a, int core_b) {
    utsname buf{};
    uname(&buf);

    std::string cpu_model = "Unknown CPU";
    std::ifstream cpuinfo("/proc/cpuinfo");
    if (cpuinfo.is_open()) {
        std::string line;
        while (std::getline(cpuinfo, line)) {
            if (line.find("model name") != std::string::npos) {
                auto pos = line.find(':');
                if (pos != std::string::npos) {
                    cpu_model = line.substr(pos + 2);
                    break;
                }
            }
        }
    }

    std::string os_name = buf.sysname;
    std::ifstream os_rel("/etc/os-release");
    if (os_rel.is_open()) {
        std::string line;
        while (std::getline(os_rel, line)) {
            if (line.rfind("PRETTY_NAME=", 0) == 0) {
                os_name = line.substr(12);
                if (!os_name.empty() && os_name.front() == '"') os_name.erase(0, 1);
                if (!os_name.empty() && os_name.back() == '"') os_name.pop_back();
                break;
            }
        }
    }

    long ncores = sysconf(_SC_NPROCESSORS_ONLN);

    std::cout << "  [System Environment]\n";
    std::cout << "    CPU Model:    " << cpu_model << " (" << ncores << " logical cores)\n";
    std::cout << "    Pinned Cores: Ping -> Core " << core_a << " | Pong -> Core " << core_b << "\n";
    std::cout << "    OS & Kernel:  " << os_name << " (" << buf.sysname << " " << buf.release << " " << buf.machine << ")\n";
    std::cout << "    Compiler:     GCC " << __VERSION__ << "\n";
}

static double percentile(const std::vector<double>& sorted, double p) {
    if (sorted.empty()) return 0.0;
    size_t idx = static_cast<size_t>((p / 100.0) * static_cast<double>(sorted.size() - 1));
    return sorted[idx];
}

int main() {
    const std::string ping_chan = "/bench_rtt_ping";
    const std::string pong_chan = "/bench_rtt_pong";

    long ncores = sysconf(_SC_NPROCESSORS_ONLN);
    int core_ping = 0;
    int core_pong = (ncores >= 2) ? 1 : 0;

    constexpr size_t warmup_iters = 10000;
    constexpr size_t measure_iters = 500000;

    std::cout << "========================================================================\n";
    std::cout << "  Cross-Core Ping-Pong RTT Benchmark (Zero-Copy Dual-Queue SDK)         \n";
    std::cout << "  Warmup: " << warmup_iters << " RTTs | Measured: " << measure_iters << " RTTs (64B Slot)       \n";
    std::cout << "------------------------------------------------------------------------\n";
    print_system_info(core_ping, core_pong);
    std::cout << "========================================================================\n\n";

    // Create both channels cleanly (replace_stale=true clears any prior interrupted run)
    ipc::Producer ping_tx(ping_chan, true);
    ipc::Producer pong_tx(pong_chan, true);

    std::atomic<bool> pong_ready{false};
    std::atomic<bool> stop_pong{false};

    // Pong thread pinned to core_pong: waits on ping_chan, immediately replies on pong_chan
    std::thread pong_thread([&]() {
        pin_thread_to_core(core_pong);
        ipc::Consumer ping_rx(ping_chan);
        pong_ready.store(true, std::memory_order_release);

        while (!stop_pong.load(std::memory_order_relaxed)) {
            const Slot* in_slot = ping_rx.peek();
            if (!in_slot) {
                cpu_pause();
                continue;
            }
            uint64_t token = *reinterpret_cast<const uint64_t*>(in_slot->payload);
            ping_rx.commit();

            Slot* out_slot = nullptr;
            while ((out_slot = pong_tx.reserve()) == nullptr) {
                cpu_pause();
            }
            out_slot->len = sizeof(uint64_t);
            *reinterpret_cast<uint64_t*>(out_slot->payload) = token;
            pong_tx.commit();
        }
    });

    pin_thread_to_core(core_ping);
    ipc::Consumer pong_rx(pong_chan);

    while (!pong_ready.load(std::memory_order_acquire)) {
        cpu_pause();
    }

    // Pre-allocate sample storage outside the hot measurement loop
    std::vector<double> rtt_samples_ns;
    rtt_samples_ns.reserve(measure_iters);

    const size_t total_iters = warmup_iters + measure_iters;
    for (size_t i = 0; i < total_iters; ++i) {
        auto t0 = std::chrono::steady_clock::now();

        // 1. Send Ping (Core 0 -> Core 1)
        Slot* out_slot = nullptr;
        while ((out_slot = ping_tx.reserve()) == nullptr) {
            cpu_pause();
        }
        out_slot->len = sizeof(uint64_t);
        *reinterpret_cast<uint64_t*>(out_slot->payload) = i;
        ping_tx.commit();

        // 2. Wait for Pong (Core 1 -> Core 0)
        const Slot* in_slot = nullptr;
        while ((in_slot = pong_rx.peek()) == nullptr) {
            cpu_pause();
        }
        [[maybe_unused]] uint64_t reply = *reinterpret_cast<const uint64_t*>(in_slot->payload);
        pong_rx.commit();

        auto t1 = std::chrono::steady_clock::now();

        if (i >= warmup_iters) {
            double rtt_ns = std::chrono::duration<double, std::nano>(t1 - t0).count();
            rtt_samples_ns.push_back(rtt_ns);
        }
    }

    stop_pong.store(true, std::memory_order_release);
    pong_thread.join();

    std::sort(rtt_samples_ns.begin(), rtt_samples_ns.end());
    double sum = std::accumulate(rtt_samples_ns.begin(), rtt_samples_ns.end(), 0.0);
    double mean_rtt = sum / static_cast<double>(rtt_samples_ns.size());

    double min_rtt = rtt_samples_ns.front();
    double p50_rtt = percentile(rtt_samples_ns, 50.0);
    double p90_rtt = percentile(rtt_samples_ns, 90.0);
    double p99_rtt = percentile(rtt_samples_ns, 99.0);
    double p999_rtt = percentile(rtt_samples_ns, 99.9);
    double max_rtt = rtt_samples_ns.back();

    std::cout << std::fixed << std::setprecision(1);
    std::cout << "  Latency Percentile   |   Full RTT (ns)   |   One-Way IPC (RTT/2, ns)\n";
    std::cout << "  ----------------------------------------------------------------------\n";
    std::cout << "  Min                  | " << std::setw(14) << min_rtt  << " ns | " << std::setw(18) << (min_rtt / 2.0)  << " ns\n";
    std::cout << "  Mean                 | " << std::setw(14) << mean_rtt << " ns | " << std::setw(18) << (mean_rtt / 2.0) << " ns\n";
    std::cout << "  p50  (Median)        | " << std::setw(14) << p50_rtt  << " ns | " << std::setw(18) << (p50_rtt / 2.0)  << " ns\n";
    std::cout << "  p90                  | " << std::setw(14) << p90_rtt  << " ns | " << std::setw(18) << (p90_rtt / 2.0)  << " ns\n";
    std::cout << "  p99                  | " << std::setw(14) << p99_rtt  << " ns | " << std::setw(18) << (p99_rtt / 2.0)  << " ns\n";
    std::cout << "  p99.9                | " << std::setw(14) << p999_rtt << " ns | " << std::setw(18) << (p999_rtt / 2.0) << " ns\n";
    std::cout << "  Max  (Tail Jitter)   | " << std::setw(14) << max_rtt  << " ns | " << std::setw(18) << (max_rtt / 2.0)  << " ns\n";
    std::cout << "========================================================================\n";

    return 0;
}
