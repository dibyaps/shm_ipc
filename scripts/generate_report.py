#!/usr/bin/env python3
"""
Parses Google Test JUnit XML reports and generates:
1. A self-contained interactive HTML dashboard (reports/index.html) using
   scripts/report_template.html and scripts/test_metadata.json.
2. A GitHub Actions Job Summary Markdown (if running inside GitHub CI).
"""

import html as html_lib
import json
import os
import platform
import subprocess
import sys
import xml.etree.ElementTree as ET

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_METADATA = {
    "category": "General",
    "tag_color": "#8b949e",
    "summary": "Standard verification test for IPC correctness and memory bounds.",
    "invariant": "Asserts post-condition match and expected state.",
    "hardware_mechanism": "Direct CPU memory execution without faults.",
}


def load_test_metadata():
    metadata_path = os.path.join(SCRIPT_DIR, "test_metadata.json")
    if not os.path.exists(metadata_path):
        return {}
    with open(metadata_path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_system_info():
    info = {
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "cores": str(os.cpu_count() or "Unknown"),
        "distro": "Linux",
        "cpu_model": "Unknown CPU",
        "compiler": "GCC",
    }

    if os.path.exists("/etc/os-release"):
        try:
            with open("/etc/os-release", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("PRETTY_NAME="):
                        info["distro"] = line.split("=", 1)[1].strip().strip('"')
                        break
        except Exception:
            pass

    if os.path.exists("/proc/cpuinfo"):
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                for line in f:
                    if "model name" in line:
                        info["cpu_model"] = line.split(":", 1)[1].strip()
                        break
        except Exception:
            pass

    try:
        res = subprocess.run(["g++", "--version"], capture_output=True, text=True, timeout=2)
        if res.returncode == 0:
            info["compiler"] = res.stdout.splitlines()[0]
    except Exception:
        pass

    return info


def parse_benchmark_log(log_path):
    """Parse Single-Copy vs Zero-Copy metrics from reports/bench_run.log."""
    res = {
        "single_copy_throughput": "N/A",
        "single_copy_latency": "N/A",
        "zero_copy_throughput": "N/A",
        "zero_copy_latency": "N/A",
        "speedup": "N/A",
        "raw": "",
    }
    if not os.path.exists(log_path):
        return res

    try:
        with open(log_path, "r", encoding="utf-8") as f:
            content = f.read()
            res["raw"] = content
            current_section = None
            for line in content.splitlines():
                if "[1] Single-Copy" in line:
                    current_section = "single"
                elif "[2] Zero-Copy" in line:
                    current_section = "zero"
                elif "Throughput:" in line:
                    parts = line.split()
                    if len(parts) >= 2:
                        if current_section == "single":
                            res["single_copy_throughput"] = parts[1]
                        elif current_section == "zero":
                            res["zero_copy_throughput"] = parts[1]
                elif "Latency:" in line:
                    parts = line.split()
                    if len(parts) >= 2:
                        if current_section == "single":
                            res["single_copy_latency"] = parts[1]
                        elif current_section == "zero":
                            res["zero_copy_latency"] = parts[1]

            sc = float(res["single_copy_latency"])
            zc = float(res["zero_copy_latency"])
            if zc > 0:
                res["speedup"] = f"{sc / zc:.1f}x"
    except Exception:
        pass

    return res


def parse_rtt_log(log_path):
    """Parse Cross-Core Ping-Pong RTT percentiles from reports/bench_rtt.log."""
    res = {
        "available": False,
        "pinned_cores": "",
        "rows": [],
        "p50_oneway": "N/A",
        "p99_oneway": "N/A",
        "raw": "",
    }
    if not os.path.exists(log_path):
        return res

    try:
        with open(log_path, "r", encoding="utf-8") as f:
            content = f.read()
            res["raw"] = content
            for line in content.splitlines():
                if "Pinned Cores:" in line:
                    res["pinned_cores"] = line.split("Pinned Cores:", 1)[1].strip()
                elif "|" in line and "ns" in line and "Full RTT" not in line:
                    parts = [p.strip() for p in line.split("|")]
                    if len(parts) == 3:
                        label, full_rtt, one_way = parts
                        res["rows"].append((label, full_rtt, one_way))
                        if label.startswith("p50"):
                            res["p50_oneway"] = one_way
                        elif label.startswith("p99 "):
                            res["p99_oneway"] = one_way
            res["available"] = len(res["rows"]) > 0
    except Exception:
        pass

    return res


def render_test_card(case):
    meta = case["meta"]
    category = html_lib.escape(meta["category"])
    tag_color = meta.get("tag_color", "#58a6ff")
    full_key = html_lib.escape(case["full_key"])
    status = case["status"]
    status_class = "failed" if status == "FAILED" else ""
    search_blob = html_lib.escape(
        f"{case['full_key']} {meta['summary']} {meta['invariant']}".lower()
    )

    return f"""
        <div class="test-card" data-category="{category}" data-search="{search_blob}">
            <div class="test-header" onclick="toggleDetails(this)">
                <div class="test-left">
                    <span class="test-status {status_class}">{status}</span>
                    <span class="test-name">{full_key}</span>
                    <span class="test-tag" style="color: {tag_color}; border-color: {tag_color}; background: {tag_color}1a;">{category}</span>
                </div>
                <div class="test-right">
                    <span class="test-time">{case['time']}s</span>
                    <span class="test-toggle">Details <span class="arrow">▼</span></span>
                </div>
            </div>
            <div class="test-details">
                <div class="detail-block">
                    <div class="detail-label">🎯 What This Actually Tests</div>
                    <div class="detail-content">{html_lib.escape(meta['summary'])}</div>
                </div>
                <div class="detail-block">
                    <div class="detail-label">🛡️ Low-Level Invariant Enforced</div>
                    <div class="detail-content"><code>{html_lib.escape(meta['invariant'])}</code></div>
                </div>
                <div class="detail-block">
                    <div class="detail-label">⚙️ Hardware / Kernel Mechanism</div>
                    <div class="detail-content">{html_lib.escape(meta['hardware_mechanism'])}</div>
                </div>
            </div>
        </div>"""


def generate_reports():
    xml_path = "reports/test_report.xml"
    html_path = "reports/index.html"
    bench_log_path = "reports/bench_run.log"
    rtt_log_path = "reports/bench_rtt.log"
    template_path = os.path.join(SCRIPT_DIR, "report_template.html")

    if not os.path.exists(xml_path):
        print(f"Error: {xml_path} not found.")
        sys.exit(1)

    test_metadata = load_test_metadata()
    sys_info = get_system_info()
    bench_data = parse_benchmark_log(bench_log_path)
    rtt_data = parse_rtt_log(rtt_log_path)

    tree = ET.parse(xml_path)
    root = tree.getroot()

    total_tests = int(root.get("tests", "0"))
    total_failures = int(root.get("failures", "0"))
    passed_tests = total_tests - total_failures
    total_time = float(root.get("time", "0.0"))

    suites_data = []
    categories = {"All"}
    test_cards_html = []

    for suite in root.findall("testsuite"):
        s_name = suite.get("name")
        cases = []
        for case in suite.findall("testcase"):
            c_name = case.get("name")
            c_time = case.get("time", "0.0")
            c_status = "FAILED" if case.find("failure") is not None else "PASSED"
            full_key = f"{s_name}.{c_name}"
            meta = test_metadata.get(full_key, DEFAULT_METADATA)
            categories.add(meta["category"])

            case_obj = {
                "name": c_name,
                "full_key": full_key,
                "time": c_time,
                "status": c_status,
                "meta": meta,
            }
            cases.append(case_obj)
            test_cards_html.append(render_test_card(case_obj))
        suites_data.append({"name": s_name, "cases": cases})

    sorted_categories = ["All"] + sorted(c for c in categories if c != "All")
    cat_buttons_html = "".join(
        f'<button class="filter-pill {"active" if c == "All" else ""}" '
        f'onclick="filterCategory(\'{html_lib.escape(c)}\')">{html_lib.escape(c)}</button>'
        for c in sorted_categories
    )

    rtt_section_html = ""
    if rtt_data["available"]:
        rtt_rows = "".join(
            f"<tr><td>{html_lib.escape(lbl)}</td>"
            f"<td style='font-family:monospace;'>{html_lib.escape(full)}</td>"
            f"<td style='font-family:monospace; color:var(--accent); font-weight:600;'>{html_lib.escape(oneway)}</td></tr>"
            for lbl, full, oneway in rtt_data["rows"]
        )
        cores_note = f" ({html_lib.escape(rtt_data['pinned_cores'])})" if rtt_data["pinned_cores"] else ""
        rtt_section_html = f"""
        <div style="margin-top: 20px; border-top: 1px solid var(--border); padding-top: 16px;">
            <div style="font-size: 14px; font-weight: 700; color: #fff; margin-bottom: 10px;">
                📡 Cross-Core Ping-Pong RTT Percentiles{cores_note}
            </div>
            <table style="width:100%; border-collapse:collapse; font-size:13px; background:#0d1117; border:1px solid var(--border); border-radius:6px; overflow:hidden;">
                <thead>
                    <tr style="background:#21262d; color:var(--text-muted); text-align:left;">
                        <th style="padding:8px 12px;">Percentile</th>
                        <th style="padding:8px 12px;">Full RTT (ns)</th>
                        <th style="padding:8px 12px;">One-Way IPC (RTT/2)</th>
                    </tr>
                </thead>
                <tbody>{rtt_rows}</tbody>
            </table>
        </div>"""

    raw_bench_html = ""
    if bench_data["raw"] or rtt_data["raw"]:
        combined_raw = "\n\n".join(x for x in [bench_data["raw"], rtt_data["raw"]] if x)
        raw_bench_html = (
            '<details class="raw-log">'
            "<summary>📄 View Full Terminal Benchmark Logs</summary>"
            f"<pre>{html_lib.escape(combined_raw)}</pre>"
            "</details>"
        )

    with open(template_path, "r", encoding="utf-8") as f:
        html_out = f.read()

    replacements = {
        "__TOTAL_TESTS__": str(total_tests),
        "__PASSED_TESTS__": str(passed_tests),
        "__TOTAL_TIME__": f"{total_time:.3f}",
        "__SPEEDUP__": html_lib.escape(bench_data["speedup"]),
        "__SINGLE_COPY_THROUGHPUT__": html_lib.escape(bench_data["single_copy_throughput"]),
        "__SINGLE_COPY_LATENCY__": html_lib.escape(bench_data["single_copy_latency"]),
        "__ZERO_COPY_THROUGHPUT__": html_lib.escape(bench_data["zero_copy_throughput"]),
        "__ZERO_COPY_LATENCY__": html_lib.escape(bench_data["zero_copy_latency"]),
        "__RTT_BENCH_SECTION__": rtt_section_html,
        "__DISTRO__": html_lib.escape(sys_info["distro"]),
        "__OS__": html_lib.escape(sys_info["os"]),
        "__CPU_MODEL__": html_lib.escape(sys_info["cpu_model"]),
        "__CORES__": html_lib.escape(sys_info["cores"]),
        "__ARCH__": html_lib.escape(sys_info["arch"]),
        "__COMPILER__": html_lib.escape(sys_info["compiler"]),
        "__CATEGORY_BUTTONS__": cat_buttons_html,
        "__TEST_CARDS__": "\n".join(test_cards_html),
        "__RAW_BENCH_LOG__": raw_bench_html,
    }
    for token, value in replacements.items():
        html_out = html_out.replace(token, value)

    try:
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_out)
        print(f"HTML Report generated at: {html_path}")
    except PermissionError:
        print(f"Note: {html_path} already exists with container permissions, skipping overwrite.")

    # GitHub Actions Job Summary
    distro = os.getenv("DISTRO_NAME", sys_info["distro"])
    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_path:
        md = f"""### Test Results — {distro}
| Total Tests | Passed | Failures | Runtime |
| :---: | :---: | :---: | :---: |
| **{total_tests}** | **{passed_tests}** | **{total_failures}** | **{total_time:.3f}s** |

#### 🖥️ Hardware & OS Environment:
| Metric | Value |
| :--- | :--- |
| **Operating System** | {sys_info['distro']} |
| **Kernel & Arch** | {sys_info['os']} ({sys_info['arch']}) |
| **CPU Model** | {sys_info['cpu_model']} ({sys_info['cores']} logical cores) |
| **Compiler** | `{sys_info['compiler']}` |

#### ⚡ Performance Highlights:
- **Zero-Copy Throughput:** `{bench_data['zero_copy_throughput']} Million msg/sec` (Latency: `{bench_data['zero_copy_latency']} ns`)
- **Single-Copy Throughput:** `{bench_data['single_copy_throughput']} Million msg/sec` (Latency: `{bench_data['single_copy_latency']} ns`)
- **Speedup:** `{bench_data['speedup']} ⚡`
- **Cross-Core Ping-Pong (One-Way):** `p50 = {rtt_data['p50_oneway']}`, `p99 = {rtt_data['p99_oneway']}`

#### Test Suite Breakdown:
| Suite | Test Case | Category | Status | Time |
| :--- | :--- | :---: | :---: | :---: |
"""
        for s in suites_data:
            for c in s["cases"]:
                md += f"| `{s['name']}` | `{c['name']}` | `{c['meta']['category']}` | {c['status']} | {c['time']}s |\n"

        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(md)
        print("GitHub Actions Step Summary written successfully.")


if __name__ == "__main__":
    generate_reports()
