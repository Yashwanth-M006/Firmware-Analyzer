# Firmware Efficiency Analyzer — Project Context Document

> **Purpose of this file:** Complete specification and design context for the Firmware Efficiency Analyzer project. Provide this file as context to any AI assistant to resume work without re-explaining the project from scratch.

---

## 1. Project Summary

A **Python-based static analysis tool** that ingests a firmware workspace and a target MCU datasheet, then produces a **confidence-tagged firmware efficiency report** — without requiring physical hardware.

The tool answers the question: *"Is this firmware using the hardware correctly?"* — covering memory placement, interrupt handler positioning, DMA buffer alignment, stack safety, and bus contention risk.

Every finding in the output report carries an explicit confidence tag so the tool never overclaims:

| Tag | Meaning |
|---|---|
| `[CALCULATED]` | Derived from datasheet arithmetic + ARMv7-M Architecture Reference Manual. Sourced, citable. |
| `[SIMULATED]` | From Renode functional execution trace. Accurate call counts, approximate timing. |
| `[STATIC]` | Ground truth from `.map`/`.elf` parsing. No estimation involved. |
| `[HEURISTIC]` | Pattern match on symbol names or section names. No timing claim made. |

---

## 2. Problem Being Solved

Most embedded engineers write firmware and only discover efficiency problems when something breaks in the field — an ISR misses its deadline, a DMA transfer corrupts memory, a stack overflow silently corrupts state. These problems are all detectable **before runtime** if you know what to look for in the build artifacts.

This tool encodes the same checks a senior embedded engineer applies by eye (reading the `.map` file, checking the linker script, reviewing section placement) into an automated pipeline that runs on any firmware workspace.

**Target users:** Embedded firmware engineers who want a pre-deployment sanity check, or students building production-quality firmware who want verification without hardware access.

---

## 3. Inputs

The tool takes three categories of input:

### 3.1 Firmware build artifacts (from the user's project)

| File | How obtained | What it provides |
|---|---|---|
| `firmware.elf` | Build output (`arm-none-eabi-gcc`) | Symbol addresses, sizes, section membership, debug info |
| `firmware.map` | `-Wl,-Map=firmware.map` linker flag | Every symbol's final address, size, and object file origin |
| `*.su` files | `-fstack-usage` compiler flag | Per-function static stack frame sizes |
| `startup_*.s` | Source file | ISR vector table — maps handler names to exception numbers |
| Linker script (`*.ld`) | Source file | Memory region definitions (ITCM, DTCM, SRAM1/2, Flash), section-to-region assignments, stack size declaration |

### 3.2 Chip profile YAML (one per MCU family, bundled with tool)

Manually constructed from the MCU's reference manual and the ARMv7-M Architecture Reference Manual. Example for STM32F746:

```yaml
# chips/stm32f746.yaml
name: STM32F746
core: cortex-m7
clock_max_mhz: 216

cache:
  icache_kb: 16
  dcache_kb: 16
  line_bytes: 32
  ways: 4
  present: true

memory_regions:
  ITCM:
    origin: 0x00000000
    size_kb: 16
    wait_states: 0
    bus_port: ITCM         # direct core interface, bypasses cache
    dma_accessible: false  # DMA cannot reach ITCM on STM32F7
  DTCM:
    origin: 0x20000000
    size_kb: 64
    wait_states: 0
    bus_port: DTCM
    dma_accessible: false
  SRAM1:
    origin: 0x20010000
    size_kb: 240
    wait_states: 0
    bus_port: AHB_S1       # AHB bus matrix slave port 1
    dma_accessible: true
  SRAM2:
    origin: 0x2004C000
    size_kb: 16
    wait_states: 0
    bus_port: AHB_S2       # separate AHB bus matrix slave port
    dma_accessible: true
  FLASH:
    origin: 0x08000000
    size_kb: 1024
    bus: AXI
    dma_accessible: false

flash_wait_states:
  # VOS1, from STM32F7 reference manual Table 4 (section 3.3.2)
  - { freq_max_mhz: 30,  ws: 0 }
  - { freq_max_mhz: 60,  ws: 1 }
  - { freq_max_mhz: 90,  ws: 2 }
  - { freq_max_mhz: 120, ws: 3 }
  - { freq_max_mhz: 150, ws: 4 }
  - { freq_max_mhz: 180, ws: 5 }
  - { freq_max_mhz: 210, ws: 6 }
  - { freq_max_mhz: 216, ws: 7 }

exception_entry_cycles: 12   # ARMv7-M ARM, section B1.5.6
vector_table_section: .isr_vector

bus_matrix:
  # Which master-slave pairs share a bus port (contention possible)
  contending_pairs:
    - masters: [CPU_D, DMA1, DMA2]
      slave: AHB_S1        # all contend on SRAM1
    - masters: [CPU_D, DMA2]
      slave: AHB_S2        # DMA2 can reach SRAM2; CPU also can
```

### 3.3 Optional: Renode simulation output

A Renode execution trace file (plain text, one instruction per line with simulated cycle count) produced by running the firmware under Renode simulation. Used for hot-path call frequency data. If absent, the tool falls back to heuristic hot-path classification.

---

## 4. What is Extracted from Each Input

### 4.1 From the `.map` file

The linker map file is the primary data source. It contains a flat listing of every symbol (function or variable) with its final address and size after linking.

**Parsing target — symbol table:**
```
 .text.adc_dma_isr       0x0000000c   0x48   build/adc.o
 .text.main_loop         0x08004120   0x340  build/main.o
 .dma_bufs.spi_rx_buf    0x20010000   0x400  build/spi.o
```

From each entry we extract:
- `section_name` — e.g. `.text.adc_dma_isr`
- `address` — final linked address (hex)
- `size` — in bytes
- `object_file` — which `.o` it came from

We then classify `address` against the chip profile's memory regions to determine **which physical memory** each symbol occupies.

**Parsing target — section size summary:**
```
   text    data     bss     dec     hex filename
  48320    1024    8192   57536    e100 firmware.elf
```

Used for section budget checks (ITCM overflow, flash near-full warning).

**Key edge cases to handle:**
- COMDAT sections (`-ffunction-sections` produces one section per function)
- LTO output (symbol names may be mangled)
- Symbols at address `0x00000000` that are genuinely in ITCM vs zero-initialised BSS at start of SRAM
- Linker-generated symbols (`__data_start`, `_estack`) — skip, they're not user code

### 4.2 From the linker script (`.ld`)

The linker script defines the memory layout and section-to-region assignments. We extract:

**MEMORY block — region definitions:**
```ld
MEMORY {
    FLASH  (rx)  : ORIGIN = 0x08000000, LENGTH = 1024K
    ITCM   (rwx) : ORIGIN = 0x00000000, LENGTH = 16K
    DTCM   (rw)  : ORIGIN = 0x20000000, LENGTH = 64K
    SRAM1  (rw)  : ORIGIN = 0x20010000, LENGTH = 240K
    SRAM2  (rw)  : ORIGIN = 0x2004C000, LENGTH = 16K
}
```

From this we get the authoritative address-to-name mapping for every region. This is ground truth — we don't rely on chip profile addresses alone; we verify them against what the user's linker script actually declares.

**SECTIONS block — what we care about:**
- Stack size: look for patterns like `. += 4096` or `_Min_Stack_Size = 0x400` inside a stack section
- Custom sections the user created: `.itcm_text`, `.dma_bufs`, `.ccm_data` — these tell us the user's **intent**
- AT > FLASH qualifiers on ITCM/DTCM sections — confirms these are load-time copy sections (correct pattern)
- Missing AT > qualifier on an ITCM section — means the section is declared but probably not being copied from flash at startup (bug)

**What we flag from the linker script alone:**
- Stack region not in DTCM (missed zero-wait-state opportunity)
- No explicit stack guard region defined (MPU not configured for overflow detection)
- DMA buffer section placed in ITCM or DTCM (unreachable by DMA — always a bug on STM32F7)
- `.itcm_text` section exceeds ITCM capacity

### 4.3 From `arm-none-eabi-objdump`

We invoke `objdump` as a subprocess on the `.elf` to extract information not available in the `.map`:

```bash
arm-none-eabi-objdump -d firmware.elf          # disassembly — for call graph
arm-none-eabi-objdump -t firmware.elf          # full symbol table with types
arm-none-eabi-objdump -h firmware.elf          # section headers with sizes and flags
arm-none-eabi-nm --size-sort firmware.elf      # symbols sorted by size
```

From the **disassembly** we build a call graph: for each function, which functions does it call (via `bl` and `blx` instructions). This lets us:
- Trace which functions are reachable from ISR vectors (hot path candidates)
- Compute worst-case call chain depth for stack analysis

From the **symbol table** (`-t`) we get symbol type flags (`T` = text/code, `D` = initialized data, `B` = BSS, `R` = read-only data) — useful for distinguishing code from data in placement checks.

### 4.4 From `.su` files (stack usage)

GCC emits one `.su` file per compiled `.c` file when `-fstack-usage` is passed. Format:

```
src/adc.c:45:12:adc_dma_isr	48	static
src/main.c:112:8:update_pid	128	static
src/main.c:200:5:log_telemetry	96	static
```

Fields: `file:line:col:function_name  frame_size  type`

`type` is one of:
- `static` — fixed frame size, fully bounded
- `dynamic` — frame grows at runtime (VLAs, `alloca`) — flag as unbounded
- `dynamic,bounded` — dynamic but with a known maximum

We parse all `.su` files in the build directory and build a `{function_name: frame_size}` dict. Combined with the call graph from objdump, we compute worst-case stack depth per call chain.

### 4.5 From `startup_*.s`

The startup assembly file contains the vector table — a list of function pointers at fixed addresses from `0x08000000`. We parse it to get the authoritative list of ISR handler names:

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

Any function whose name appears in this table is an ISR. This is the ground truth for Rule 1 (ISR placement check) — we don't rely on naming conventions like `_IRQHandler` suffix alone.

---

## 5. Rule Engine

Five finding categories, in priority order:

### Rule 1 — ISR placement (CALCULATED penalty)

**Check:** Is any ISR handler placed in FLASH instead of ITCM?

**Why it matters:** On first call after a cache eviction, a Flash-resident ISR incurs the full cache miss penalty. This adds jitter to interrupt latency — the ISR may run in 125 ns normally but 460 ns after a cache eviction. For hard real-time systems this jitter is unacceptable.

**How penalty is calculated:**
```python
def calc_isr_latency_ns(freq_mhz, region, chip):
    cycle_ns = 1000.0 / freq_mhz
    hw_entry = chip['exception_entry_cycles']   # 12, from ARMv7-M ARM B1.5.6
    if region in ('ITCM', 'DTCM'):
        fetch_penalty = 0
    else:
        ws = lookup_wait_states(freq_mhz, chip)
        fetch_penalty = ws + 1              # flash word fetch cycles
    return (hw_entry + fetch_penalty) * cycle_ns
```

At 216 MHz, 7WS: ITCM = 55.5 ns, Flash = 92.5 ns calculated minimum. Real measured values are ~125 ns and ~460 ns respectively (the gap accounts for bus arbitration and pipeline effects not modeled in the simple formula).

**Report output:**
```
[WARNING] [CALCULATED — ARMv7-M ARM B1.5.6 + STM32F7 RM Table 4]
  adc_dma_isr (72 bytes) at 0x08004120 — placed in FLASH.
  Calculated entry latency: 92.5 ns (ITCM) vs 176 ns (Flash, WS penalty).
  Jitter risk: cache eviction can extend to ~460 ns cold-cache.
  Fix: __attribute__((section(".itcm_text"))) on handler declaration.
```

### Rule 2 — DMA bus-port contention (CALCULATED + HEURISTIC)

**Check:** Are any DMA source/destination buffers in the same AHB bus matrix slave port as a region the CPU accesses frequently?

**How detected:**
1. Find all symbols in sections matching DMA buffer patterns (`.dma_bufs`, names containing `_buf`, `_dma`, `rx_`, `tx_`) — **HEURISTIC**
2. Look up which bus port each buffer's region connects to (from chip profile `bus_port` field)
3. Check the chip profile `bus_matrix.contending_pairs` to determine if CPU and DMA share that port
4. Flag contending pairs

**Penalty model:**
Based on published STM32F7 bus matrix behavior: CPU bandwidth degradation of ~30–35% when competing for the same SRAM bank with DMA. Labeled `[HEURISTIC]` because buffer identification relies on naming patterns.

### Rule 3 — ITCM/DTCM section overflow (STATIC)

**Check:** Does the sum of all symbols mapped to ITCM exceed the ITCM capacity from the chip profile?

This is a pure arithmetic check on `.map` data — fully ground truth, no estimation.

```
[CRITICAL] [STATIC]
  .itcm_text section: 15,420 bytes used / 16,384 bytes capacity (94.1%).
  No room for additional ISR handlers. Add -Wl,--print-memory-usage to
  your build to monitor this automatically.
```

### Rule 4 — Stack worst-case overflow risk (STATIC)

**Check:** Does the worst-case call chain's total stack requirement exceed a safe fraction of the declared stack size?

**Algorithm:**
```python
def worst_case_stack(call_graph, stack_usage, entry_func):
    # DFS through call graph, summing frame sizes
    # Detect and flag recursion separately (unbounded, cannot be checked statically)
    # Return (max_depth_bytes, call_chain_path, has_recursion)
```

**Threshold:** Warn at >80% of declared stack, critical at >90%.

**Recursion handling:** If any cycle is detected in the call graph, flag it as a separate `[STATIC]` finding: "Recursion detected in call chain X→Y→X. Stack depth unbounded — `-fstack-usage` cannot bound this. Audit manually."

### Rule 5 — DMA buffer alignment (STATIC)

**Check:** Is any identified DMA buffer 32-byte aligned?

On STM32F7 with D-cache enabled, cache maintenance operations (`SCB_CleanDCache_by_Addr`, `SCB_InvalidateDCache_by_Addr`) operate on full 32-byte cache lines. If a DMA buffer is not 32-byte aligned, the cache operation will affect adjacent data — a silent data corruption source.

```
[INFO] [STATIC]
  spi_rx_buf at 0x20010004 — not 32-byte aligned (offset 4).
  If D-cache is enabled, cache maintenance will corrupt 28 bytes
  before the buffer. Fix: __attribute__((aligned(32)))
```

---

## 6. Renode Simulation Layer

### Why Renode, not QEMU

Renode (open source, by Antmicro) is preferred over QEMU for this project because:
- Ships `.repl` platform description files for STM32F4, STM32F7, and dozens of other Cortex-M parts
- Better peripheral model coverage (DMA, NVIC, SysTick behave correctly)
- Has a built-in execution tracer that logs per-function call counts
- Used in real industrial CI pipelines for exactly this use case (pre-hardware firmware validation)

QEMU STM32 support is patchier and the timing model is less faithful for peripherals.

### What Renode provides

After loading the `.elf` and running for a simulated time window:
- **Call counts per function** — accurate (functional simulation is exact)
- **Relative execution time** — approximate (Renode does not model cache effects, bus arbitration stalls, or pipeline hazards for most STM32 platforms)

### How it integrates

```python
import subprocess

def run_renode_trace(elf_path, platform_repl, sim_duration_ms=2000):
    """
    Launches Renode headless, loads ELF, runs for sim_duration_ms,
    captures execution trace, returns parsed call frequency dict.
    """
    resc_script = f"""
    mach create
    machine LoadPlatformDescription @{platform_repl}
    sysbus LoadELF @{elf_path}
    cpu CreateExecutionTracing "trace" @/tmp/exec_trace.txt PC
    emulation RunFor "{sim_duration_ms}ms"
    quit
    """
    # Write .resc, run Renode headless, parse /tmp/exec_trace.txt
    ...
```

The trace file maps PC values to function names (resolved via the ELF symbol table) and counts how many times each function executes.

### Honest limitation to state in the report

```
NOTE: Simulated execution (Renode) provides accurate call counts and
control flow but does NOT model cache effects, bus arbitration stalls,
or pipeline hazards. Timing figures from simulation are functional
approximations only. All timing penalty estimates are [CALCULATED]
from datasheet formulas, not from simulation.
```

---

## 7. Output Report Format

Terminal output (ANSI color) and optionally a plain-text file. Structure:

```
====================================================
 FIRMWARE EFFICIENCY REPORT
 Project : motor_controller_fw
 Target  : STM32F746VG @ 216 MHz / VOS1
 Tool    : firmware-analyzer v0.1
 Date    : 2026-07-07
====================================================

OVERALL SCORE: 68 / 100
  Deductions: isr_in_flash (-15), stack_risk (-30), itcm_overflow (-10),
              unaligned_dma_buf (-7)

──────────────────────────────────────────────────
FINDINGS (4 total: 1 critical, 2 warnings, 1 info)
──────────────────────────────────────────────────

[CRITICAL] [STATIC] stack_overflow_risk
  Worst-case call chain: main → update_pid → log_telemetry
  Stack usage: 3,840 / 4,096 bytes (93.7%) — 256 byte margin
  All frames bounded (no recursion detected).

[WARNING] [CALCULATED — ARMv7-M ARM B1.5.6, STM32F7 RM §3.3.2]
  isr_in_flash: adc_dma_isr at 0x08004210 (Flash)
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

──────────────────────────────────────────────────
DYNAMIC PROFILE [SIMULATED — Renode, functional only]
──────────────────────────────────────────────────
  main_loop       : 1,024 calls — 34.1% of instruction count (HOT)
  update_pid      : 1,024 calls — 18.3% of instruction count (HOT)
  adc_dma_isr     : 2,048 calls — 9.7% of instruction count
  log_telemetry   : 128 calls  — 2.1% of instruction count

  Hot-path static prediction: CONFIRMED by simulation.

──────────────────────────────────────────────────
MEMORY MAP SUMMARY [STATIC]
──────────────────────────────────────────────────
  FLASH  : 48,320 / 1,048,576 bytes (4.6%)
  ITCM   : 15,420 / 16,384 bytes   (94.1%) ← near capacity
  DTCM   : 2,048  / 65,536 bytes   (3.1%)
  SRAM1  : 12,288 / 245,760 bytes  (5.0%)
  SRAM2  : 0      / 16,384 bytes   (0.0%)
  Stack  : 3,840  / 4,096 bytes    (93.7%) ← [CRITICAL]

──────────────────────────────────────────────────
CONFIDENCE KEY
──────────────────────────────────────────────────
  [STATIC]     Ground truth from .map/.elf — no estimation.
  [CALCULATED] Datasheet formula — cited, not measured.
  [SIMULATED]  Renode functional trace — relative ranking only.
  [HEURISTIC]  Pattern match — no timing claim made.
====================================================
```

---

## 8. Scoring Model

```python
WEIGHTS = {
    'stack_overflow_risk':   30,   # can cause silent data corruption
    'itcm_overflow':         25,   # hard link error if exceeded
    'dma_bus_contention':    20,   # bandwidth penalty, hard to debug
    'isr_in_flash':          15,   # latency jitter, determinism loss
    'unaligned_dma_buffer':  10,   # cache maintenance bug
}

def compute_score(findings):
    penalty = sum(WEIGHTS[f['rule']] for f in findings)
    return max(0, 100 - penalty)
```

---

## 9. Tool Architecture

```
firmware_analyzer/
│
├── main.py                   # CLI entry point
│   # Usage: python main.py --elf firmware.elf \
│   #                       --map firmware.map \
│   #                       --ld linker.ld \
│   #                       --chip chips/stm32f746.yaml \
│   #                       --su-dir build/ \
│   #                       [--renode-trace exec_trace.txt] \
│   #                       [--freq-mhz 216]
│
├── parsers/
│   ├── map_parser.py         # Parse .map → list of Symbol(name, addr, size, section, obj)
│   ├── ld_parser.py          # Parse linker script → MemoryRegion[], StackConfig
│   ├── su_parser.py          # Parse .su files → {func: frame_bytes}
│   ├── elf_parser.py         # Invoke objdump → call graph, symbol types
│   └── startup_parser.py     # Parse startup_*.s → list of ISR handler names
│
├── models/
│   ├── chip_profile.py       # Load + validate chip YAML
│   ├── symbol.py             # Symbol dataclass
│   └── finding.py            # Finding dataclass (rule, severity, tag, message, fix)
│
├── analysis/
│   ├── region_classifier.py  # Map symbol address → memory region name
│   ├── call_graph.py         # Build call graph from objdump disassembly
│   ├── stack_analyzer.py     # Worst-case stack depth DFS
│   ├── timing_model.py       # Datasheet-derived latency calculations
│   └── rules/
│       ├── isr_placement.py
│       ├── bus_contention.py
│       ├── itcm_overflow.py
│       ├── stack_risk.py
│       └── dma_alignment.py
│
├── simulation/
│   └── renode_runner.py      # Launch Renode headless, parse trace
│
├── report/
│   ├── terminal_report.py    # ANSI color terminal output
│   └── text_report.py        # Plain text file output
│
└── chips/
    ├── stm32f746.yaml
    ├── stm32f407.yaml
    └── stm32g474.yaml
```

---

## 10. Key Implementation Details

### 10.1 Region classification

```python
def classify_address(addr: int, regions: dict) -> str:
    """
    Cross-reference a symbol address against linker-script-derived
    region boundaries. Returns region name or 'UNKNOWN'.
    Priority: use linker script regions first (user intent),
    fall back to chip profile if linker script is incomplete.
    """
    for name, (start, end) in regions.items():
        if start <= addr < end:
            return name
    return 'UNKNOWN'
```

### 10.2 Call graph construction from objdump

```python
import re, subprocess
from collections import defaultdict

def build_call_graph(elf_path: str) -> dict:
    """
    Disassemble ELF, find all BL/BLX instructions, map
    caller function → set of callee functions.
    Returns: {caller_name: [callee_name, ...]}
    """
    result = subprocess.run(
        ['arm-none-eabi-objdump', '-d', elf_path],
        capture_output=True, text=True
    )
    call_graph = defaultdict(set)
    current_func = None
    func_pattern = re.compile(r'^[0-9a-f]+ <([^>]+)>:')
    call_pattern = re.compile(r'\bbl[x]?\s+[0-9a-f]+ <([^>+]+)')

    for line in result.stdout.splitlines():
        fm = func_pattern.match(line)
        if fm:
            current_func = fm.group(1)
            continue
        if current_func:
            cm = call_pattern.search(line)
            if cm:
                call_graph[current_func].add(cm.group(1))
    return dict(call_graph)
```

### 10.3 Worst-case stack depth

```python
def worst_case_stack_depth(
    call_graph: dict,
    stack_usage: dict,
    entry: str,
    visited: set = None
) -> tuple[int, list, bool]:
    """
    Returns (max_bytes, call_chain, has_recursion).
    has_recursion=True means depth is unbounded — flag separately.
    """
    if visited is None:
        visited = set()
    if entry in visited:
        return (0, [entry], True)   # cycle detected
    visited = visited | {entry}
    own = stack_usage.get(entry, 0)
    callees = call_graph.get(entry, set())
    if not callees:
        return (own, [entry], False)

    best = (0, [], False)
    for callee in callees:
        depth, chain, recurse = worst_case_stack_depth(
            call_graph, stack_usage, callee, visited
        )
        if depth > best[0] or recurse:
            best = (depth, chain, recurse)

    total = own + best[0]
    return (total, [entry] + best[1], best[2])
```

### 10.4 Timing model

```python
def lookup_wait_states(freq_mhz: float, chip: dict) -> int:
    for entry in chip['flash_wait_states']:
        if freq_mhz <= entry['freq_max_mhz']:
            return entry['ws']
    raise ValueError(f"Frequency {freq_mhz} MHz exceeds chip maximum")

def calc_isr_penalty_ns(
    freq_mhz: float,
    handler_region: str,
    chip: dict
) -> dict:
    """
    Returns dict with itcm_ns, flash_cold_ns, flash_warm_ns,
    and source citation string.
    """
    cycle_ns = 1000.0 / freq_mhz
    hw_entry = chip['exception_entry_cycles']
    ws = lookup_wait_states(freq_mhz, chip)
    line_words = chip['cache']['line_bytes'] // 4
    miss_penalty = line_words * (ws + 1)

    return {
        'itcm_ns':       hw_entry * cycle_ns,
        'flash_warm_ns': (hw_entry + ws + 1) * cycle_ns,
        'flash_cold_ns': (hw_entry + miss_penalty) * cycle_ns,
        'citation':      f"ARMv7-M ARM §B1.5.6 ({hw_entry} cy entry) + "
                         f"STM32F7 RM Table 4 ({ws} WS at {freq_mhz} MHz)"
    }
```

---

## 11. Constraints and Honest Limitations

| Limitation | Impact | Mitigation in report |
|---|---|---|
| No real hardware | Timing figures are calculated/estimated | Every timing number tagged `[CALCULATED]` with source |
| Renode doesn't model cache | Simulated cycle counts ≠ real silicon timing | Renode findings tagged `[SIMULATED]` with explicit caveat |
| `.su` can't bound recursion | Stack overflow risk undercountable for recursive code | Recursion flagged explicitly as `[STATIC]` unbounded finding |
| DMA buffer detection is heuristic | May miss DMA buffers with unusual names | Tag `[HEURISTIC]`, note in report that user should audit manually |
| Call graph from static disassembly | Function pointers (callbacks, vtables) break the graph | Flag functions with indirect calls as "call graph may be incomplete" |
| Single chip frequency assumption | User may run at lower clock | Accept `--freq-mhz` argument; default to chip maximum (conservative) |

---

## 12. Development Phases

### Phase 1 — Core parsers (Week 1–2)
- [ ] `.map` parser with symbol classification
- [ ] Linker script parser (MEMORY block + SECTIONS stack size)
- [ ] Chip profile YAML loader and validator
- [ ] Region classifier
- [ ] CLI skeleton with `--elf`, `--map`, `--ld`, `--chip` arguments
- [ ] Memory map summary output (static only, no rules yet)

**Milestone:** `python main.py --elf fw.elf --map fw.map --ld linker.ld --chip chips/stm32f746.yaml` prints a correct memory map table.

### Phase 2 — Rule engine (Week 3–4)
- [ ] `objdump` call graph builder
- [ ] `.su` parser
- [ ] ISR placement rule (Rule 1)
- [ ] ITCM overflow rule (Rule 3)
- [ ] Stack risk rule (Rule 4)
- [ ] DMA alignment rule (Rule 5)
- [ ] Scoring engine
- [ ] Full terminal report

**Milestone:** Tool runs on a real STM32F4 project (e.g. the bootloader from the resume) and produces a correct, non-crashing report.

### Phase 3 — Timing model and bus contention (Week 5)
- [ ] `timing_model.py` with full citation strings
- [ ] Bus contention rule (Rule 2) with heuristic buffer detection
- [ ] Chip profiles for STM32F407 and STM32G474

**Milestone:** All 5 rules firing correctly on test projects.

### Phase 4 — Renode integration (Week 6)
- [ ] Renode headless runner
- [ ] Trace parser
- [ ] Hot-path classification and dynamic profile section in report

**Milestone:** Full report with all confidence tags, running on two different projects.

---

## 13. Resume Line

> *"Python static analysis tool that ingests firmware workspace artifacts (`.elf`, `.map`, linker script) and a chip-profile YAML derived from STM32 reference manuals to produce a confidence-tagged efficiency report. Rule engine covers ISR placement, DMA bus contention, ITCM overflow, worst-case stack depth via `-fstack-usage` + call-graph traversal, and unaligned DMA buffer detection. Integrates Renode simulation for hot-path call frequency. Every finding tagged `[CALCULATED]`, `[SIMULATED]`, or `[STATIC]` to distinguish sourced estimates from pattern matches."*

---

## 14. Interview Talking Points

**"Why confidence tags instead of just giving numbers?"**
Because without a board, every timing figure is either calculated from a datasheet formula or inferred from a functional simulator that doesn't model cache. Conflating those with measured data would be dishonest and would undermine trust in the tool. The tags let the user know exactly how much to rely on each finding.

**"How accurate are your ISR penalty estimates?"**
The calculated figures use the ARMv7-M Architecture Reference Manual exception entry cycle count (12 cycles, from section B1.5.6) plus the flash wait-state penalty from the STM32F7 reference manual. The formula gives a lower bound — real silicon is typically 2–3× higher due to bus arbitration and pipeline effects not captured in the model. The report says this explicitly.

**"Why not just use a real board?"**
The tool is designed for pre-hardware validation — during bring-up, in CI, or when hardware isn't available. Even with a board, static analysis catches placement bugs that won't manifest in typical testing (e.g., a cold-cache ISR latency spike that only occurs after a long idle period).

**"What can't the tool detect?"**
Function pointers break the static call graph — any callback or ISR registered at runtime won't be traced. The stack analysis may undercount worst-case depth in those cases. Recursion is flagged but not bounded. Cache hit rates can't be statically predicted without cycle-accurate simulation. All of these are documented limitations in the report.
