# Firmware Efficiency Analyzer

> **A Python-based static and dynamic analysis tool for ARM Cortex-M firmware.**  
> Ingests your build artifacts, compares them against a chip-profile datasheet, and produces a confidence-tagged efficiency report — without requiring physical hardware.

---

## Table of Contents

- [Overview](#overview)
- [What It Checks](#what-it-checks)
- [Confidence Tags](#confidence-tags)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Quick Start](#quick-start)
- [CLI Reference](#cli-reference)
- [Required Inputs](#required-inputs)
  - [Firmware Build Artifacts](#firmware-build-artifacts)
  - [Chip Profile YAML](#chip-profile-yaml)
  - [Optional: Renode Trace](#optional-renode-trace)
- [Project Structure](#project-structure)
- [SDK Reference](#sdk-reference)
  - [Parsers](#parsers)
  - [Models](#models)
  - [Analysis Engine](#analysis-engine)
  - [Rule Engine](#rule-engine)
  - [Simulation Layer](#simulation-layer)
  - [Reporting](#reporting)
- [Rule Engine Deep Dive](#rule-engine-deep-dive)
  - [Rule 1 — ISR Placement](#rule-1--isr-placement)
  - [Rule 2 — DMA Bus Contention](#rule-2--dma-bus-contention)
  - [Rule 3 — ITCM Overflow](#rule-3--itcm-overflow)
  - [Rule 4 — Stack Overflow Risk](#rule-4--stack-overflow-risk)
  - [Rule 5 — DMA Buffer Alignment](#rule-5--dma-buffer-alignment)
  - [Rule 6 — No Explicit Stack Section](#rule-6--no-explicit-stack-section)
  - [Chip-Specific Rules](#chip-specific-rules)
- [Chip Profiles](#chip-profiles)
  - [Supported Chips](#supported-chips)
  - [YAML Schema](#yaml-schema)
  - [Adding a New Chip](#adding-a-new-chip)
- [Scoring Model](#scoring-model)
- [Sample Output](#sample-output)
- [Renode Integration](#renode-integration)
- [Limitations](#limitations)

---

## Overview

Most embedded engineers discover firmware efficiency problems only when something fails in the field — an ISR misses its deadline, a DMA transfer corrupts memory, or a stack overflow silently corrupts state. These issues are detectable **before runtime** by reading the build artifacts with the right knowledge.

The Firmware Efficiency Analyzer encodes the same checks a senior embedded engineer applies by eye (reading `.map` files, auditing linker scripts, reviewing section placement) into an automated pipeline that runs on any ARM Cortex-M firmware workspace.

**What it answers:**
- Is this firmware using the hardware correctly?
- Are ISR handlers placed in zero-wait-state memory?
- Are DMA buffers aligned for D-cache safety?
- Could a stack overflow happen under the worst-case call chain?
- Is ITCM nearly full?
- Are DMA and CPU competing for the same bus port?

**Target users:** Embedded firmware engineers who need a pre-deployment sanity check, or developers building production-quality firmware who want automated verification without hardware access.

---

## What It Checks

| Rule | Category | Severity |
|---|---|---|
| ISR handler in FLASH instead of ITCM/CCM | Interrupt latency / determinism | WARNING |
| DMA bus matrix contention (CPU + DMA on same AHB port) | Bandwidth / throughput | WARNING |
| ITCM section over capacity | Hard link error risk | CRITICAL |
| Worst-case stack depth exceeds safe threshold | Stack overflow / silent corruption | CRITICAL |
| Unaligned DMA buffer (D-cache maintenance corruption) | Data integrity | INFO |
| No explicit stack section in linker script | Stack safety | WARNING |
| Chip-specific constraints (e.g., no ITCM on STM32F407) | Architecture correctness | INFO |

---

## Confidence Tags

Every finding carries an explicit confidence tag so the tool never overclaims:

| Tag | Meaning |
|---|---|
| `[STATIC]` | Ground truth from `.map`/`.elf` parsing. No estimation involved. |
| `[CALCULATED]` | Derived from datasheet arithmetic + ARMv7-M Architecture Reference Manual. Sourced and citable. |
| `[SIMULATED]` | From Renode functional execution trace. Accurate call counts, approximate timing. |
| `[HEURISTIC]` | Pattern match on symbol or section names. No timing claim made. |

---

## Prerequisites

| Dependency | Purpose | Required |
|---|---|---|
| Python 3.9+ | Runtime | Yes |
| `arm-none-eabi-objdump` | ELF disassembly for call graph | Yes |
| `pyyaml` | Chip profile YAML parsing | Yes |
| `pyelftools` | ELF fallback parsing | Optional |
| `capstone` | Disassembly fallback | Optional |
| Renode | Live hardware simulation | Optional |

Install Python dependencies:

```bash
pip install pyyaml pyelftools capstone
```

Ensure `arm-none-eabi-objdump` is on your `PATH` (part of the [GNU Arm Embedded Toolchain](https://developer.arm.com/downloads/-/gnu-rm)).

---

## Installation

```bash
git clone https://github.com/your-org/firmware-analyzer.git
cd firmware-analyzer
pip install pyyaml
```

No build step required — the tool runs directly as a Python script.

---

## Quick Start

```bash
python main.py \
  --elf    path/to/firmware.elf \
  --map    path/to/firmware.map \
  --ld     path/to/linker.ld \
  --chip   chips/stm32f746.yaml \
  --su-dir path/to/build/ \
  --startup path/to/startup_stm32f746xx.s \
  --freq-mhz 216
```

**Minimal run** (no stack analysis, no ISR detection):

```bash
python main.py \
  --elf firmware.elf \
  --map firmware.map \
  --ld  linker.ld \
  --chip chips/stm32f407.yaml
```

**With live Renode simulation:**

```bash
python main.py \
  --elf firmware.elf \
  --map firmware.map \
  --ld  linker.ld \
  --chip chips/stm32f746.yaml \
  --renode-repl platform/stm32f746.repl \
  --renode-sim-ms 2000
```

**With a pre-captured Renode trace:**

```bash
python main.py \
  --elf firmware.elf \
  --map firmware.map \
  --ld  linker.ld \
  --chip chips/stm32f746.yaml \
  --renode-trace exec_trace.txt
```

---

## CLI Reference

| Argument | Type | Required | Description |
|---|---|---|---|
| `--elf` | path | ✅ | Path to `firmware.elf` |
| `--map` | path | ✅ | Path to `firmware.map` |
| `--ld` | path | ✅ | Path to the linker script (`.ld`) |
| `--chip` | path | ✅ | Path to chip profile YAML (e.g. `chips/stm32f746.yaml`) |
| `--su-dir` | path | — | Directory containing `.su` files (enables stack analysis) |
| `--startup` | path | — | Path to startup assembly file (enables ISR detection) |
| `--freq-mhz` | float | — | MCU frequency in MHz (defaults to chip profile max) |
| `--renode-trace` | path | — | Path to a pre-captured Renode trace file |
| `--renode-repl` | path | — | Path to Renode `.repl` platform description (triggers live simulation) |
| `--renode-sim-ms` | int | — | Duration to run Renode simulation, default: `2000` ms |

---

## Required Inputs

### Firmware Build Artifacts

These come from your normal firmware build process.

#### `firmware.elf`

The linked ELF binary. Provides symbol addresses, sizes, section membership, and debug info.

**How to produce:**
```bash
arm-none-eabi-gcc ... -o firmware.elf
```

#### `firmware.map`

The linker map file. Contains every symbol's final address, size, and source object file.

**How to produce:**  
Add `-Wl,-Map=firmware.map` to your linker flags.

The parser extracts symbols in this format:
```
 .text.adc_dma_isr       0x0000000c   0x48   build/adc.o
 .text.main_loop         0x08004120   0x340  build/main.o
 .dma_bufs.spi_rx_buf    0x20010000   0x400  build/spi.o
```

It also extracts special linker-computed symbols: `_estack`, `__bss_end__`, `_Min_Stack_Size`, etc.

#### `.su` files (stack usage)

Per-function static stack frame sizes emitted by GCC.

**How to produce:**  
Add `-fstack-usage` to your compiler flags. GCC emits one `.su` file per compiled `.c` file.

File format:
```
src/adc.c:45:12:adc_dma_isr    48    static
src/main.c:112:8:update_pid   128    static
src/main.c:200:5:log_telemetry 96   static
```

Frame types:
- `static` — fixed frame size, fully bounded
- `dynamic` — frame grows at runtime (VLAs, `alloca`) — flagged as unbounded
- `dynamic,bounded` — dynamic but with a known maximum

#### `startup_*.s`

The startup assembly file containing the vector table. Used to identify all ISR handler names.

```asm
g_pfnVectors:
    .word  _estack
    .word  Reset_Handler
    .word  NMI_Handler
    .word  HardFault_Handler
    ...
    .word  DMA1_Stream0_IRQHandler
    .word  ADC_IRQHandler
```

Every function pointer in this table is treated as an ISR entry point.

#### Linker script (`.ld`)

Provides memory region definitions, section-to-region assignments, and stack size declarations.

```ld
MEMORY {
    FLASH  (rx)  : ORIGIN = 0x08000000, LENGTH = 1024K
    ITCM   (rwx) : ORIGIN = 0x00000000, LENGTH = 16K
    DTCM   (rw)  : ORIGIN = 0x20000000, LENGTH = 64K
    SRAM1  (rw)  : ORIGIN = 0x20010000, LENGTH = 240K
    SRAM2  (rw)  : ORIGIN = 0x2004C000, LENGTH = 16K
}
```

---

### Chip Profile YAML

A YAML file describing the target MCU's memory topology, bus matrix, cache configuration, and flash wait-state table. These are bundled with the tool in the `chips/` directory.

See the [Chip Profiles](#chip-profiles) section for the full schema and how to add new chips.

---

### Optional: Renode Trace

A plain-text execution trace captured from Renode simulation. Each line contains a simulated cycle count and program counter value. The tool resolves PC addresses to function names via the ELF symbol table and builds a call frequency profile.

If not provided, dynamic profile data is omitted and hot-path analysis falls back to heuristics.

---

## Project Structure

```
firmware_analyzer/
│
├── main.py                     # CLI entry point and analysis pipeline
│
├── parsers/
│   ├── map_parser.py           # .map → list of Symbol objects
│   ├── ld_parser.py            # linker script → MemoryRegion[], stack config
│   ├── su_parser.py            # .su files → {func_name: frame_bytes}
│   ├── elf_parser.py           # arm-none-eabi-objdump → disassembly, call graph
│   └── startup_parser.py       # startup_*.s → list of ISR handler names
│
├── models/
│   ├── chip_profile.py         # YAML chip profile loader and validator
│   ├── symbol.py               # Symbol dataclass (name, address, size, section, obj)
│   └── finding.py              # Finding dataclass (rule, severity, tag, message, fix)
│
├── analysis/
│   ├── region_classifier.py    # Symbol address → memory region name
│   ├── call_graph.py           # Build call graph from disassembly
│   ├── stack_analyzer.py       # Worst-case stack depth DFS
│   ├── timing_model.py         # Datasheet-derived latency calculations
│   └── rules/
│       ├── isr_placement.py    # Rule 1: ISR in Flash vs ITCM
│       ├── bus_contention.py   # Rule 2: DMA/CPU AHB bus contention
│       ├── itcm_overflow.py    # Rule 3: ITCM section capacity check
│       ├── stack_risk.py       # Rule 4: Worst-case stack overflow
│       ├── dma_alignment.py    # Rule 5: 32-byte DMA buffer alignment
│       ├── stack_section.py    # Rule 6: No explicit stack section
│       └── chip_specific.py    # Chip-specific constraint checks
│
├── simulation/
│   └── renode_runner.py        # Renode headless runner and trace parser
│
├── report/
│   ├── terminal_report.py      # ANSI color terminal output + scoring
│   └── text_report.py          # Plain-text file output
│
└── chips/
    ├── stm32f746.yaml           # STM32F746 (Cortex-M7, 216 MHz, ITCM/DTCM)
    ├── stm32f407.yaml           # STM32F407 (Cortex-M4, 168 MHz, CCM)
    └── stm32g474.yaml           # STM32G474 (Cortex-M4, 170 MHz, CCM)
```

---

## SDK Reference

### Parsers

#### `parsers/map_parser.py`

```python
from parsers.map_parser import parse_map_file, parse_map_special_symbols

symbols = parse_map_file("firmware.map")
# → List[Symbol]

linker_syms = parse_map_special_symbols("firmware.map")
# → {'_estack': 0x20020000, '_Min_Stack_Size': 4096, ...}
```

**`parse_map_file(filepath: str) → List[Symbol]`**  
Parses a GCC linker `.map` file and returns every symbol with its name, address, size, section, and source object file. Handles single-line and split two-line GNU linker output formats. Zero-size symbols are skipped.

**`parse_map_special_symbols(filepath: str) → dict`**  
Extracts linker-computed special symbols (`_estack`, `__bss_end__`, `_Min_Stack_Size`, etc.) whose values are fully resolved expressions (like `ORIGIN(SRAM) + LENGTH(SRAM)`). These are more reliable than parsing the `.ld` file directly.

---

#### `parsers/ld_parser.py`

```python
from parsers.ld_parser import parse_ld_file, parse_ld_symbols

regions = parse_ld_file("linker.ld")
# → {'FLASH': MemoryRegion(origin=0x08000000, length=1048576, attrs='rx'), ...}

ld_syms = parse_ld_symbols("linker.ld")
# → {'_Min_Stack_Size': 0x400, '_estack': ...}
```

**`parse_ld_file(filepath: str) → dict[str, MemoryRegion]`**  
Parses the `MEMORY {}` block to extract every named region with its origin, length, and attribute flags (`rx`, `rw`, `rwx`).

**`parse_ld_symbols(filepath: str) → dict`**  
Resolves `ORIGIN()` and `LENGTH()` expressions and stack size declarations within `SECTIONS {}`. Falls back gracefully when expressions cannot be resolved statically.

---

#### `parsers/su_parser.py`

```python
from parsers.su_parser import parse_su_files

stack_usage = parse_su_files("path/to/build/")
# → {'adc_dma_isr': 48, 'update_pid': 128, 'log_telemetry': 96}
```

**`parse_su_files(directory: str) → dict[str, int]`**  
Walks a directory, finds all `.su` files, and builds a `{function_name: frame_bytes}` mapping. Functions with `dynamic` (unbounded) frame types are flagged separately in the stack risk rule.

---

#### `parsers/elf_parser.py`

```python
from parsers.elf_parser import run_objdump_disassembly

disassembly = run_objdump_disassembly("firmware.elf")
# → raw disassembly text (str) from arm-none-eabi-objdump -d
```

**`run_objdump_disassembly(elf_path: str) → str`**  
Shells out to `arm-none-eabi-objdump -d`. Falls back to `pyelftools` + `capstone` if the toolchain binary is not on `PATH`. Returns raw disassembly text consumed by the call graph builder.

---

#### `parsers/startup_parser.py`

```python
from parsers.startup_parser import parse_startup_file

isr_names = parse_startup_file("startup_stm32f746xx.s")
# → ['Reset_Handler', 'NMI_Handler', 'HardFault_Handler', 'DMA1_Stream0_IRQHandler', ...]
```

**`parse_startup_file(filepath: str) → List[str]`**  
Parses the `g_pfnVectors` (or equivalent) section in the startup assembly file and returns every function pointer name listed in the vector table. This is the authoritative ISR list — do not rely on naming conventions alone.

---

### Models

#### `models/symbol.py`

```python
from models.symbol import Symbol

sym = Symbol(
    name="adc_dma_isr",
    address=0x0000000C,
    size=72,
    section=".text.adc_dma_isr",
    object_file="build/adc.o"
)
```

Fields:

| Field | Type | Description |
|---|---|---|
| `name` | `str` | Symbol name (function or variable) |
| `address` | `int` | Final linked address (integer) |
| `size` | `int` | Size in bytes |
| `section` | `str` | Section name (e.g. `.text.adc_dma_isr`, `.dma_bufs.spi_rx_buf`) |
| `object_file` | `str` | Source `.o` file |

---

#### `models/finding.py`

```python
from models.finding import Finding

f = Finding(
    rule="isr_in_flash",
    severity="WARNING",
    tag="[CALCULATED — ARMv7-M ARM B1.5.6]",
    message="adc_dma_isr at 0x08004120 (FLASH).\n  Calculated latency: ~176 ns vs ~55.6 ns in ITCM.",
    fix='__attribute__((section(".itcm_text")))'
)
```

Fields:

| Field | Type | Description |
|---|---|---|
| `rule` | `str` | Machine-readable rule identifier |
| `severity` | `str` | `"CRITICAL"`, `"WARNING"`, or `"INFO"` |
| `tag` | `str` | Confidence tag string (see [Confidence Tags](#confidence-tags)) |
| `message` | `str` | Human-readable description of the finding |
| `fix` | `str` | Suggested remediation |

---

#### `models/chip_profile.py`

```python
from models.chip_profile import load_chip_profile

chip = load_chip_profile("chips/stm32f746.yaml")
# → dict with keys: name, core, clock_max_mhz, cache, memory_regions,
#                   flash_wait_states, exception_entry_cycles,
#                   vector_table_section, bus_matrix
```

**`load_chip_profile(filepath: str) → dict`**  
Loads and validates a chip YAML profile. Raises `ValueError` if required keys are missing.

---

### Analysis Engine

#### `analysis/region_classifier.py`

```python
from analysis.region_classifier import classify_address

region = classify_address(0x0000000C, linker_regions, chip_regions)
# → "ITCM"

region = classify_address(0x08004120, linker_regions, chip_regions)
# → "FLASH"
```

**`classify_address(addr: int, linker_regions: dict, chip_regions: dict) → str`**  
Maps a symbol address to a memory region name by checking against linker-script-derived region boundaries first, then falling back to chip profile boundaries. Returns `"UNKNOWN"` if no region matches.

Priority: linker script regions take precedence over chip profile (linker script is the user's actual intent).

---

#### `analysis/call_graph.py`

```python
from analysis.call_graph import build_call_graph_from_disassembly

call_graph = build_call_graph_from_disassembly(disassembly_text)
# → {'main': {'update_pid', 'log_telemetry'}, 'update_pid': {'memcpy'}, ...}
```

**`build_call_graph_from_disassembly(disassembly: str) → dict[str, set[str]]`**  
Parses `BL` and `BLX` instructions from objdump output to build a static call graph. Returns a dict mapping each function to the set of functions it directly calls.

> **Limitation:** Function pointers, callbacks, and vtables break the static call graph. Functions with indirect calls are not automatically included. The stack analysis may undercount worst-case depth in those cases.

---

#### `analysis/stack_analyzer.py`

```python
from analysis.stack_analyzer import analyze_all_stacks

max_depth, max_chain, has_recursion = analyze_all_stacks(
    call_graph, stack_usage, entry_points={"main", "adc_dma_isr"}
)
# max_depth: 3840 (bytes)
# max_chain: ['main', 'update_pid', 'log_telemetry']
# has_recursion: False
```

**`analyze_all_stacks(call_graph, stack_usage, entry_points) → tuple[int, list, bool]`**  
Runs a DFS through the call graph starting from each entry point, summing `.su` frame sizes to compute worst-case stack depth. Detects cycles and flags them as unbounded recursion. Returns the maximum depth found across all entry points.

---

#### `analysis/timing_model.py`

```python
from analysis.timing_model import calc_isr_penalty_ns, lookup_wait_states

ws = lookup_wait_states(freq_mhz=216, chip=chip_profile)
# → 7  (from STM32F7 RM Table 4)

penalty = calc_isr_penalty_ns(freq_mhz=216, handler_region="FLASH", chip=chip_profile)
# → {
#     'itcm_ns':       55.6,
#     'flash_warm_ns': 92.6,
#     'flash_cold_ns': 351.9,
#     'citation':      'ARMv7-M ARM §B1.5.6 (12 cy entry) + STM32F7 RM Table 4 (7 WS at 216 MHz)'
#   }
```

**`lookup_wait_states(freq_mhz: float, chip: dict) → int`**  
Looks up the flash wait-state count for the given frequency from the chip profile's `flash_wait_states` table.

**`calc_isr_penalty_ns(freq_mhz, handler_region, chip) → dict`**  
Calculates ISR entry latency for ITCM, warm-cache Flash, and cold-cache Flash. All results include a `citation` string referencing the exact datasheet section used.

Formula:
```
cycle_ns       = 1000.0 / freq_mhz
hw_entry_ns    = exception_entry_cycles × cycle_ns        # ARMv7-M ARM B1.5.6
flash_warm_ns  = (hw_entry_cycles + wait_states + 1) × cycle_ns
flash_cold_ns  = (hw_entry_cycles + cache_line_words × (wait_states + 1)) × cycle_ns
```

---

### Rule Engine

All rules follow the same interface:

```python
findings: List[Finding] = check_rule(symbols, ..., chip_regions, chip_profile)
```

Each rule is independently importable and testable.

---

### Simulation Layer

#### `simulation/renode_runner.py`

```python
from simulation.renode_runner import run_renode_trace, parse_renode_trace

# Live simulation
trace_file = run_renode_trace(
    elf_path="firmware.elf",
    platform_repl="platform/stm32f746.repl",
    sim_duration_ms=2000
)

# Parse pre-captured trace
dynamic_profile = parse_renode_trace("exec_trace.txt", symbols)
# → {'main_loop': 1024, 'update_pid': 1024, 'adc_dma_isr': 2048, ...}
```

**`run_renode_trace(elf_path, platform_repl, sim_duration_ms) → str`**  
Writes a temporary `.resc` script, launches Renode headless, runs the firmware for the specified time window, and returns the path to the captured trace file.

**`parse_renode_trace(trace_file, symbols) → dict[str, int]`**  
Parses the Renode execution trace, resolves PC addresses to function names using the ELF symbol table, and returns an instruction-count-per-function dict.

---

### Reporting

#### `report/terminal_report.py`

```python
from report.terminal_report import compute_score, print_terminal_report

score = compute_score(findings)               # → int (0–100)
print_terminal_report(findings, score, dynamic_profile)
```

**`compute_score(findings: List[Finding]) → int`**  
Computes the firmware efficiency score by subtracting penalty weights for each finding. Score is clamped to `[0, 100]`.

**`print_terminal_report(findings, score, dynamic_profile=None)`**  
Prints a structured terminal report with findings sorted by severity (CRITICAL first), score summary, memory map, and optional dynamic profile section.

---

## Rule Engine Deep Dive

### Rule 1 — ISR Placement

**Module:** `analysis/rules/isr_placement.py`

**Check:** Is any ISR handler placed in FLASH instead of ITCM/DTCM/CCM?

**Why it matters:** On Cortex-M7, an ISR in Flash incurs the full flash wait-state penalty plus a cache-line fill on a cold miss. This adds jitter to interrupt latency that cannot be bounded statically — the ISR may execute in 55 ns under warm-cache conditions but take 352 ns after a cache eviction.

**Calculated penalty (STM32F746 @ 216 MHz, 7 WS):**

| Placement | Calculated Latency | Cold-Cache Worst Case |
|---|---|---|
| ITCM | ~55.6 ns | ~55.6 ns (zero jitter) |
| FLASH (warm) | ~92.6 ns | ~351.9 ns |

**Formula references:**
- ARMv7-M Architecture Reference Manual, §B1.5.6 — exception entry cycles (12)
- STM32F7 Reference Manual, Table 4 — flash wait states vs. frequency

**Fix:**
```c
void __attribute__((section(".itcm_text"))) adc_dma_isr(void) { ... }
```

---

### Rule 2 — DMA Bus Contention

**Module:** `analysis/rules/bus_contention.py`

**Check:** Are DMA source/destination buffers in the same AHB bus matrix slave port as memory the CPU accesses frequently?

**How it works:**
1. Identifies DMA buffer symbols by section name (`.dma_bufs`) — `[HEURISTIC]`
2. Looks up which AHB bus port each buffer's memory region connects to (from chip profile `bus_port` field)
3. Checks `bus_matrix.contending_pairs` in the chip profile to determine if CPU and DMA share that port
4. Exempts the port if the CPU stack and data are confirmed to reside on a different port (e.g., CPU in DTCM, DMA in SRAM1)

**Published bandwidth degradation:** ~30–35% CPU bandwidth loss when competing for the same SRAM bank with DMA (STM32F7 bus matrix behavior).

**Example scenario — no contention:**
- DMA buffer in SRAM1 (AHB_S1)
- CPU stack and `.data`/`.bss` in DTCM (D-bus, isolated)
- Result: CPU does not use AHB_S1 → no contention → `INFO` finding

**Example scenario — contention:**
- DMA buffer in SRAM1 (AHB_S1)
- CPU `.data` also in SRAM1 (AHB_S1)
- Result: CPU and DMA share AHB_S1 → `WARNING` (-20 points)

---

### Rule 3 — ITCM Overflow

**Module:** `analysis/rules/itcm_overflow.py`

**Check:** Does the sum of all symbols mapped to ITCM exceed the ITCM capacity?

This is a pure arithmetic check on `.map` data. ITCM overflow results in a hard linker error at build time; a near-overflow warning gives early notice.

**Thresholds:**
- > 90% capacity → `WARNING`
- > 100% capacity → `CRITICAL`

---

### Rule 4 — Stack Overflow Risk

**Module:** `analysis/rules/stack_risk.py`

**Check:** Does the worst-case call chain's total stack requirement exceed a safe fraction of the declared stack size?

**Algorithm:**
- DFS through the call graph from each entry point (`main` + all ISR handlers)
- Sum `.su` frame sizes along each path
- Track cycles → flag as unbounded recursion
- Compare worst-case depth against `_Min_Stack_Size`

**Thresholds:**

| Usage | Severity |
|---|---|
| > 80% of declared stack | WARNING |
| > 90% of declared stack | CRITICAL |
| Recursion detected | CRITICAL (unbounded) |

**Also checks:**
- Stack placement: Is `_estack` in DTCM (zero wait-state push/pop, DMA-isolated)? If stack is in SRAM instead of CCM/DTCM, reports `INFO` improvement opportunity.
- No explicit stack section in the linker script (separate Rule 6)

---

### Rule 5 — DMA Buffer Alignment

**Module:** `analysis/rules/dma_alignment.py`

**Check:** Is any DMA buffer 32-byte aligned?

**Why it matters:** Cortex-M7's D-cache operates on 32-byte cache lines. Cache maintenance operations (`SCB_CleanDCache_by_Addr`, `SCB_InvalidateDCache_by_Addr`) round down the start address to the nearest 32-byte boundary and operate on whole lines. An unaligned buffer will corrupt adjacent variables sharing the same cache line — a silent data corruption source.

**Detection:** Symbols in sections matching `.dma*` or `dma` whose address is not a multiple of 32.

**Fix:**
```c
uint8_t __attribute__((aligned(32))) spi_rx_buf[512];
```

**Note:** STM32F407 (Cortex-M4) has no D-cache, so alignment is a forward-compatibility best practice rather than a correctness requirement on that chip.

---

### Rule 6 — No Explicit Stack Section

**Module:** `analysis/rules/stack_section.py`

**Check:** Does the linker script define an explicit stack section?

Without an explicit stack section, the stack silently grows downward from `_estack` into heap or `.bss` — no MPU guard is possible. An explicit section enables stack overflow detection via hardware MPU null-pointer trapping.

---

### Chip-Specific Rules

**Module:** `analysis/rules/chip_specific.py`

Rules that are only applicable to certain chip families:

**`check_no_itcm_chip`** — On STM32F407 (Cortex-M4), ITCM does not exist. If the startup file lists ISRs but the chip has no ITCM, reports an `INFO` finding noting the ISR must remain in Flash or CCM.

**`check_stack_in_sram_not_ccm`** — On chips with CCM (e.g., STM32F407, STM32G474), if the stack is placed in SRAM instead of CCM, reports an improvement opportunity. CCM provides zero-wait-state stack operations and is isolated from DMA.

---

## Chip Profiles

### Supported Chips

| File | Chip | Core | Max Clock | TCM |
|---|---|---|---|---|
| `chips/stm32f746.yaml` | STM32F746 | Cortex-M7 | 216 MHz | ITCM 16 KB + DTCM 64 KB |
| `chips/stm32f407.yaml` | STM32F407 | Cortex-M4 | 168 MHz | CCM 64 KB |
| `chips/stm32g474.yaml` | STM32G474 | Cortex-M4 | 170 MHz | CCM 32 KB |

---

### YAML Schema

```yaml
name: STM32F746             # Human-readable chip name
core: cortex-m7             # cortex-m4 | cortex-m7
clock_max_mhz: 216          # Maximum rated CPU frequency

cache:
  icache_kb: 16             # Instruction cache size in KB (0 if absent)
  dcache_kb: 16             # Data cache size in KB (0 if absent)
  line_bytes: 32            # Cache line size (always 32 for Cortex-M7)
  ways: 4                   # Cache associativity
  present: true             # true | false

memory_regions:
  ITCM:
    origin: 0x00000000      # Base address (integer or hex)
    size_kb: 16             # Size in KiB
    wait_states: 0          # Wait states for CPU access (0 = zero-wait)
    bus_port: ITCM          # Logical bus port identifier
    dma_accessible: false   # Can DMA controllers access this region?
  FLASH:
    origin: 0x08000000
    size_kb: 1024
    bus_port: AXI
    dma_accessible: false
  # ... additional regions

flash_wait_states:           # Ordered list: freq_max_mhz → wait state count
  - { freq_max_mhz: 30,  ws: 0 }
  - { freq_max_mhz: 60,  ws: 1 }
  - { freq_max_mhz: 216, ws: 7 }

exception_entry_cycles: 12  # ARMv7-M ARM §B1.5.6 (always 12 for standard Cortex-M)
vector_table_section: .isr_vector

bus_matrix:
  contending_pairs:          # Master-slave pairs that share a bus port
    - masters: [CPU_D, DMA1, DMA2]
      slave: AHB_S1          # All three contend on SRAM1
    - masters: [CPU_D, DMA2]
      slave: AHB_S2
```

---

### Adding a New Chip

1. Create `chips/<chip_name>.yaml` following the schema above.
2. Source the following from the chip's Reference Manual:
   - `MEMORY` block: region origins and sizes (Section: *Memory map*)
   - `flash_wait_states`: VOS1 wait-state table (Section: *Embedded Flash*)
   - `bus_matrix.contending_pairs`: AHB master-slave connections (Section: *Bus matrix*)
   - `exception_entry_cycles`: 12 for all standard ARMv7-M/ARMv8-M devices
3. Set `dma_accessible: false` for ITCM and DTCM (architectural constraint on all STM32F7 devices).
4. Pass the new profile with `--chip chips/<chip_name>.yaml`.

---

## Scoring Model

The tool computes an overall firmware efficiency score out of 100 by deducting penalty points for each finding:

| Rule | Penalty Points | Rationale |
|---|---|---|
| `stack_recursion` | -30 | Unbounded stack depth — undetectable at analysis time |
| `stack_overflow_risk` | -30 | Silent data corruption if overflow occurs |
| `itcm_overflow_risk` | -25 | Hard linker failure if budget exceeded |
| `dma_bus_contention` | -20 | Bandwidth degradation, difficult to debug |
| `isr_in_flash` | -15 | Latency jitter, determinism loss |
| `no_explicit_stack_section` | -10 | Stack overflow undetectable at runtime |
| `unaligned_dma_buffer` | -10 | D-cache maintenance data corruption |
| Positive / INFO findings | 0 | No deduction; informational only |

```
OVERALL SCORE: max(0, 100 - sum(penalties))
```

---

## Sample Output

```
====================================================
 FIRMWARE EFFICIENCY REPORT
====================================================

OVERALL SCORE: 68 / 100
  Deductions: isr_in_flash (-15), stack_risk (-30), itcm_overflow (-10),
              unaligned_dma_buf (-7)

--------------------------------------------------
FINDINGS (4 total: 1 critical, 2 warnings, 1 info)
--------------------------------------------------

[CRITICAL] [STATIC] stack_overflow_risk
  Worst-case call chain: main → update_pid → log_telemetry
  Stack usage: 3,840 / 4,096 bytes (93.7%) — 256 byte margin
  All frames bounded (no recursion detected).

[WARNING] [CALCULATED — ARMv7-M ARM §B1.5.6, STM32F7 RM §3.3.2] isr_in_flash
  adc_dma_isr at 0x08004210 (FLASH)
  Calculated latency: ~176 ns (vs ~56 ns in ITCM)
  Cold-cache jitter risk: up to ~460 ns
  Fix: __attribute__((section(".itcm_text")))

[WARNING] [STATIC] itcm_overflow_risk
  .itcm_text: 15,420 / 16,384 bytes (94.1%)
  Headroom: 964 bytes. Adding one more handler may exceed capacity.

[INFO] [STATIC] unaligned_dma_buffer
  spi_rx_buf at 0x20010004 — 4-byte aligned, requires 32-byte.
  D-cache maintenance will affect adjacent memory.
  Fix: __attribute__((aligned(32)))

--------------------------------------------------
DYNAMIC PROFILE [SIMULATED — Renode, functional only]
--------------------------------------------------
  main_loop           : 1,024 instrs - 34.1% of total (HOT)
  update_pid          : 1,024 instrs - 18.3% of total (HOT)
  adc_dma_isr         :   512 instrs -  9.7% of total
  log_telemetry       :   128 instrs -  2.1% of total

  NOTE: Simulated execution (Renode) provides accurate control flow but
  does NOT model cache effects or bus arbitration. Timing is functional only.

--------------------------------------------------
MEMORY MAP SUMMARY [STATIC]
--------------------------------------------------
  FLASH  : 48,320 / 1,048,576 bytes ( 4.6%)
  ITCM   : 15,420 / 16,384 bytes   (94.1%) ← near capacity
  DTCM   :  2,048 / 65,536 bytes   ( 3.1%)
  SRAM1  : 12,288 / 245,760 bytes  ( 5.0%)
  SRAM2  :      0 / 16,384 bytes   ( 0.0%)

====================================================
```

---

## Renode Integration

[Renode](https://renode.io/) by Antmicro is used for optional dynamic profiling. It is preferred over QEMU because:

- Ships pre-built `.repl` platform descriptions for STM32F4, STM32F7, and many other Cortex-M devices
- Better peripheral model coverage (DMA, NVIC, SysTick, GPIO)
- Built-in execution tracer that logs per-instruction PC values
- Used in real industrial CI pipelines for pre-hardware firmware validation

### What Renode provides

| Data | Accuracy |
|---|---|
| Call counts per function | Accurate (functional simulation is exact) |
| Relative execution time | Approximate (no cache, bus, or pipeline modeling for most STM32 platforms) |

### Honest limitation

> Simulated execution (Renode) provides accurate call counts and control flow but does **not** model cache effects, bus arbitration stalls, or pipeline hazards. Timing figures from simulation are functional approximations only. All timing penalty estimates are `[CALCULATED]` from datasheet formulas, not from simulation.

---

## Limitations

| Limitation | Impact | How Reported |
|---|---|---|
| No real hardware | Timing figures are calculated, not measured | Every timing figure tagged `[CALCULATED]` with source citation |
| Renode doesn't model cache | Simulated cycle counts ≠ real silicon timing | Renode findings tagged `[SIMULATED]` with explicit caveat |
| `-fstack-usage` can't bound recursion | Stack depth undercountable for recursive code | Recursion flagged as `[STATIC]` unbounded finding |
| DMA buffer detection is heuristic | May miss buffers with unusual names | Tagged `[HEURISTIC]`; user should audit manually |
| Static call graph misses function pointers | Callbacks, vtables break graph | Functions with indirect calls flagged as "call graph may be incomplete" |
| Single MCU frequency assumed | User may run at lower clock | `--freq-mhz` accepted; defaults to chip maximum (conservative) |
| Veneer symbols filtered | Linker-generated trampolines excluded | Filtered automatically, logged if verbose mode enabled |

---

## License

[MIT License](LICENSE)

---

## Contributing

Contributions are welcome. To add support for a new MCU:
1. Add a chip YAML in `chips/` following the [YAML Schema](#yaml-schema).
2. Test against a real firmware `.map` and `.ld` for that target.
3. Open a pull request with the YAML and a sample test case.

To add a new analysis rule:
1. Create `analysis/rules/<rule_name>.py`.
2. Implement `check_<rule_name>(...) → List[Finding]`.
3. Add the rule call in `main.py`.
4. Add the rule's penalty weight in `report/terminal_report.py → WEIGHTS`.
