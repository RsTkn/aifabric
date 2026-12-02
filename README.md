# AI Fabric Designer

Generates the network design and bill of materials for GPU clusters on **Supermicro
Tomahawk 5 / Tomahawk 6** switches, for NVIDIA (HGX H100/H200/B200/B300, GB200/GB300 NVL72,
HGX Rubin, Vera Rubin NVL144) and AMD (MI300X/MI325X/MI355X, Helios MI450) platforms.

Back-end switch families you can choose between:

| Switch | Gen | Faceplate / optics | Lanes | Fits |
|---|---|---|---|---|
| SSE-T8164 | TH5 51.2T | 64 x 800G OSFP, pluggable (2xDR4 twin MPO-12, or DR8 MPO-16) | 100G | CX-7, CX-8 (B300/GB300), Pollara 400 |
| SSE-T8264S | TH6 102.4T | 64 x 1.6T OSFP1600, pluggable (2xDR4 -> 2 x MPO-12) | 200G | CX-9 (Rubin / Vera Rubin), Vulcano (Helios) |
| SSE-T8264C | TH6 102.4T CPO | 64 x 1.6T co-packaged optics, MMC-16 connectors, liquid | 200G | CX-9 (Rubin / Vera Rubin), Vulcano (Helios) |

The tool rejects lane-rate mismatches. For example, ConnectX-8 (8 x 100G) on either TH6 box (SSE-T8264S or SSE-T8264C) fails validation.

It covers four networks:

| Network | What it sizes |
|---|---|
| Back-end (scale-out) | Rail-optimized leaf/spine per plane; 1-, 2- or 3-tier; multi-plane; breakout-aware radix |
| Front-end | Dual-homed leaf pairs, spines and border leaves; storage can be converged onto it |
| Storage | Optional dedicated leaf/spine fabric |
| OOB | 1G management leaves, aggregation pair, console servers |

Every link turns into transceivers (with OSFP flat-top or finned-top heatsink per end), fibers and spares.
Optics are checked for lane-rate compatibility, e.g. a 200G-lane ConnectX-8 against a 100G-lane TH5 port.

## Quick start

```bash
pip install -r requirements.txt          # PyYAML, openpyxl (Python 3.8+)
python3 -m aifabric examples/h100-1k.yaml -o out/h100-1k
python3 -m aifabric catalog              # list platforms and switches
python3 -m aifabric serve                # web UI on http://127.0.0.1:8080
python3 -m unittest discover -s tests    # tests
```

Each design run writes:

- `*-bom.xlsx`: Summary, BOM (with price formulas), BOM by network, per-network sheets, Cabling, Validation
- `*-design.md`: the design document
- `*-bom.csv` and `*-design.json`
- `*-topology-<network>.svg`: tiered diagrams; back-end leaves are coloured by rail

## Input file

Only `cluster.platform` and a size (`gpus`, `nodes` or `racks`) are required.
Everything else has defaults (see `DEFAULTS` in `aifabric/design.py`).

```yaml
project: {name: "H100 1K cluster"}
cluster:
  platform: hgx-h100            # key from aifabric/data/platforms.yaml
  gpus: 1024
  overrides: {backend_nic: {count: 8}}   # optional per-platform overrides
backend:  {leaf: SSE-T8164, spine: SSE-T8164, planes: 1, oversubscription: 1.0,
           rail_optimized: true, nic_media: dr}   # dr | sr | aoc | dac
frontend: {leaf: SSE-T8196, spine: SSE-T8164, border_leaves: 2}
storage:  {mode: converged, nodes: 16, ports_per_node: 2, speed: 400}   # or mode: dedicated
oob:      {leaf: SSE-G3748, agg: SSE-F3648}
spares:   {optics_pct: 5, cables_pct: 2, switch_per: 20}
```

## Catalogs (edit these)

- `aifabric/data/switches.yaml` lists the Supermicro models with their port groups, breakouts, lane rate, RU and cooling.
  Supermicro doesn't name the ASIC on its index page, so it is inferred from switching capacity (`asic_inferred: true`).
  `power_w` is blank; fill it in from the datasheets.
- `aifabric/data/platforms.yaml` holds NIC count, speed, cage and lane rate per node, plus nodes per rack and OOB ports.
  These are typical values, so confirm them against your server SKU.
- `aifabric/data/prices.yaml` is an empty price list. The tool never invents prices.
  Pass your quote with `--prices my_prices.yaml`, keyed by the BOM `Part` column.

## Planes and cluster size

`backend.planes` is `auto` (default) or a number. Two plane modes are supported:

- **port** (multiplane): each NIC port is broken out across planes, e.g. 800G -> 4 x 200G with one leg per plane.
  Every GPU is in every plane, and lower per-plane speed raises switch radix, so very large clusters stay at 2 tiers.
  The NIC optic is e.g. `OSFP 800G 4xDR2` with an MPO-16 -> 4 x MPO-12 breakout harness.
  The allowed plane counts per platform are set by `plane_options` in `platforms.yaml`:

  | Platform | NIC ports per GPU | Allowed planes | Fan-out per NIC port |
  |---|---|---|---|
  | HGX B300 / GB300 NVL72 | 2 x 400G (ConnectX-8, one 800G OSFP cage) | 2, 4 | 1 / 2 planes (400G / 200G) |
  | Vera Rubin NVL144 / HGX Rubin | 2 x 800G (ConnectX-9, one 1.6T OSFP cage) | 2, 4, 8 | 1 / 2 / 4 planes (800G / 400G / 200G) |
  | Helios | 2 x Vulcano 800G (one 1.6T OSFP cage, like ConnectX-9) | 2, 4, 8 | 1 / 2 / 4 planes (800G / 400G / 200G) |

  Every multiplane platform has 2 port groups per GPU. Planes = 2 x legs per port, and a NIC port fans out
  to at most 4 planes (4 planes -> 2 leaves per port, 8 planes -> 4 leaves per port). When two ports share
  a cage, the transceiver is counted once per cage (e.g. one OSFP 1.6T 8xDR1 carries both ConnectX-9 ports' legs).

  Any other plane count is rejected. A split is also rejected when the per-plane speed falls below one SerDes lane.

- **hybrid**: NIC groups x port split. For example, Helios with 2 Vulcano per GPU: 2 NIC groups x 4 x 200G = 8 planes.
  Every GPU still has a leg in every plane.

### Scalable units (SU)

One SU per plane = one leaf per rail, serving as many nodes as a leaf has downlinks at the per-plane speed.
With `su.align: rack` (the default), the SU rounds down to whole racks. You can force a size with `su.racks_per_su`.

| Platform, switch | Planes | SU | Leaf ports used | Max GPUs at 2 tiers |
|---|---|---|---|---|
| B300, SSE-T8164 | 2 x 400G / 4 x 200G | 16 / 32 racks (64 / 128 nodes) | 100% | 8,192 / 32,768 |
| GB300 NVL72, SSE-T8164 | 2 x 400G / 4 x 200G | 3 / 7 racks | 84% / 98% | 6,912 / 32,256 |
| Vera Rubin NVL144, SSE-T8264S | 2 / 4 / 8 | 3 / 7 / **14** racks | 84% / 98% / 98% | 6,912 / 32,256 / 129,024 |
| Helios, SSE-T8264S | 2 / 4 / 8 | 3 / 7 / **14** racks | 84% / 98% / 98% | 6,912 / 32,256 / 129,024 |
- **nic**: the node's NICs are distributed across planes, e.g. Helios with 2-3 NICs per GPU.
  In auto mode this is only used when every GPU still gets a NIC in every plane.
  Explicit rail-only splits are allowed but come with a warning.

`backend.uplink_speed`: `native`, `match` (break uplinks out to the endpoint speed for a larger spine radix), or `auto`.

Every run lists the **plane options** it considered: tiers, switches, optics, max GPUs at 2 tiers, and lane compatibility.
It also prints a **switch comparison** of the best design on SSE-T8164 vs SSE-T8264S vs SSE-T8264C.
Front-end and storage fabrics break out uplinks, and grow to 3 tiers when 2 tiers no longer fit.

Reference points (all 2-tier, lane-compatible):

| Cluster | Switch | Plane design |
|---|---|---|
| 32K x B300 | SSE-T8164 | 4 planes x 200G |
| 64 x GB300 NVL72 | SSE-T8164 | 2 planes |
| 64 x Vera Rubin NVL144 | SSE-T8264S or SSE-T8264C | 2 planes x 800G |
| 512 x Vera Rubin NVL144 | SSE-T8264C | multiplane |

128K x B300 on SSE-T8164 needs 3 tiers. Neither TH6 box takes ConnectX-8.

## Growth: scalable units, phases and BOM blocks

The cluster size is the **target**. Phases say how you get there:

```yaml
growth:
  phases:                         # each phase in SUs or racks; anything left becomes "Remaining build-out"
    - {name: Day-1, sus: 1}
    - {name: Expansion 1, racks: 14}
  # or: initial_sus: 1, step_sus: 1
```

Policy: spines and super-spines are sized for the target and deployed on day 1, so adding an SU never re-cables
existing leaves. Each BOM line is tagged with a **scope**:

| Scope | What grows with it |
|---|---|
| Per SU | back-end leaves and their uplinks, spine-side optics for that SU, NIC optics, front-end compute leaves, OOB leaves and patching |
| Core | back-end spines and super-spines (day 1) |
| Common | front-end/storage spines, border leaves, storage fabric, OOB aggregation, console servers (day 1) |

Outputs: Excel sheets **SU BOM** (one repeatable SU), **Core & common BOM**, **Phase plan** and **Phase BOM**
(parts x phases). Phase quantities always add up to the full BOM; spares are computed per phase.
The design report and the UI's Growth tab show the same plan.

## Port maps (back-end cabling plan)

Every design gets a full back-end port map:

- `*-portmap-nic-leaf.csv`: one row per NIC leg, with cable ID, plane, SU, rack, node, GPU, NIC, breakout leg, rail,
  leaf, leaf port (`12/3` = faceplate 12, breakout sub-port 3), NIC optic and harness, leaf optic and harness, and fiber.
- `*-portmap-fabric.csv`: leaf uplink -> spine port (and pod spine -> super-spine for 3-tier), with optics and fiber.
- Excel sheets "Port map NIC-leaf (SU1)" and "Port map fabric (SU1)" hold SU 1. Every SU repeats that pattern.
- The UI's Port map tab shows SU 1 and has buttons to download both full CSVs.

Conventions: on every switch, downlinks come first and uplinks follow. Leaves are named `P<plane>-SU<su>-L<rail>`,
spines `P<plane>-S<nn>`, nodes `R<rack>-N<slot>`. NIC i belongs to plane group i % G and rail i // G.
Leg l of a group-g NIC goes to plane g*S + l (G = NIC groups, S = port split).
The design run self-checks the map: every NIC leg is mapped once, no switch port is used twice, and every port is within radix.

## Multiplane cabling: fiber shuffle cassettes

When NIC ports are split across planes, the NIC-to-leaf cabling defaults to shuffle cassettes
(`backend.cabling: auto`; use `harness` for per-port breakout harnesses and per-leg jumpers).
Each NIC port is one MPO-12 (DR4), and the NIC and leaf optics are plain dual-MPO 2xDR4 modules.
The cassette moves each port's legs onto per-plane leaf connectors. Sizes are switch-side x NIC-side connectors:

| Leaf connector | 4 planes (2 legs per port) | 8 planes (4 legs per port) |
|---|---|---|
| Pluggable 1.6T / 800G, dual MPO-12 (SSE-T8264S, SSE-T8164) | 2x2 | 4x4 |
| CPO MMC-16 (SSE-T8264C) | 2x4 | 4x8 |

One cassette serves k consecutive nodes on one rail and one port group, where k is the NIC-side size.
The port map gives every leg its shuffle ID, input, output and leaf connector. The self-check confirms each
cassette input takes one NIC port and each output lands on one leaf connector.

## Hall layout and cable lengths

Each design models a data hall to turn the port map into orderable cable lengths:

- **Rows:** one SU per row, split into rows of up to `max_racks_per_row`. Each SU has a network group at the row
  end or middle: shuffle/patch racks (4 cassettes per RU), then back-end leaf racks.
- **Core rows:** back-end spines and super-spines, front-end, storage and OOB aggregation switches.
- **Cable length:** overhead-tray route (|dx| + |dy|) plus rise/drop plus slack, rounded up to a standard length
  (1, 2, 3, 5, 7, 10, 15, 20, 25, 30, 40, 50 ... m).

```yaml
layout: {rack_width_m: 0.6, rack_depth_m: 1.2, aisle_m: 1.2, max_racks_per_row: 24,
         network_position: end, vertical_m: 3, slack_m: 2}
```

Outputs:

- Back-end jumper BOM lines split by length (e.g. `MPO-12 APC SMF jumper (Type-B), 15 m`).
- Length columns in both port-map CSVs (exact and standard length; NIC->shuffle and shuffle->leaf separately).
- Excel sheets Layout, Rack elevations and Cable lengths.
- A floor-plan SVG, and a Layout tab in the UI.

Front-end, storage and OOB cables still say "length per floor plan".

## How the back-end is sized

1. `endpoints/plane = nodes × NICs/node ÷ planes` (NICs/node must divide evenly into the planes).
2. The leaf splits into downlinks and uplinks by the oversubscription ratio.
   Downlinks use breakout to reach the NIC speed, e.g. one TH5 800G port serves 2 × 400G.
3. Rail-optimized: one scalable unit (SU) = *leaf downlinks* nodes, and each rail gets its own leaf in each SU.
   Small clusters pack several rails onto one leaf.
4. The spine count is the smallest that divides the leaf uplinks evenly (equal links per leaf–spine pair).
   A plane that doesn't fit 2 tiers moves to 3 tiers (pods + super-spine groups).
5. The design is validated: plane balance, port radix, bandwidth conservation, NIC optics = NIC ports, and optics lane compatibility.

## Layout

```
aifabric/
  catalog.py     catalog loading, port groups, breakout rules
  clos.py        leaf/spine/super-spine sizing (pure arithmetic)
  optics.py      link group -> transceivers, fibers, AOC/DAC
  design.py      orchestration, BOM consolidation, spares, validation
  export/        xlsx, markdown/csv/json, svg
  server.py      stdlib HTTP server + JSON API for the web UI
  cli.py
web/             single-page UI (index.html, app.js, style.css)
examples/        Vera Rubin 56-rack phased (growth), H100 1K, B300 8K 4-plane, GB300 16-rack (TH5), Vera Rubin 64-rack on
                 TH6-S (MPO-12) and TH6-C (MMC-16), MI355X 2K, Helios 8-rack 2-plane
tests/
```
