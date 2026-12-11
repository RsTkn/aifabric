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

It covers five networks:

| Network | What it sizes |
|---|---|
| Back-end (scale-out) | Rail-optimized leaf/spine per plane (rails are never converged: every rail has its own leaf even in small clusters; spines join the rails); 1-, 2- or 3-tier; multiplane; breakout-aware radix; shuffle cassettes or shuffler trunk cables |
| Front-end | Dual-homed leaf pairs (cluster-wide or per back-end SU), spines, border leaves, optional dedicated storage / control leaf pairs and edge-router links; storage can be converged onto it |
| Storage | Optional dedicated leaf/spine fabric |
| OOB | **tiered** (default, every platform): one OOB switch per compute rack (built into rack-scale systems: GB200/GB300 NVL72, Vera Rubin NVL144, Helios; an SSE-G3850 per rack for HGX / OAM servers) and one access switch per network rack, each dual-homed with 2 x 100G to an aggregation MC-LAG pair; aggregation dual-homed (1 x 100G to each core) to the OOB core MC-LAG pair; a distribution MC-LAG tier when the aggregation switches outnumber the core ports; MC-LAG peer links in the BOM; console servers. **flat**: 1G leaves in compute racks + one aggregation pair |
| In-band management | Per-node 1/10G ports -> access switches packed across racks -> aggregation pairs -> core pair |

Every link turns into transceivers (with OSFP flat-top or finned-top heatsink per end), fibers and spares.
Optics are checked for lane-rate compatibility, e.g. a 200G-lane ConnectX-9 against a 100G-lane TH5 port.

Each platform can carry its own **reference defaults** (`config_defaults` in `platforms.yaml`). They are applied
before your input, so any of them can still be overridden, and the web UI fills them in when you pick the platform.
AMD Helios uses this for the Supermicro 140-rack reference architecture (see [AMD Helios](#amd-helios-reference-architecture)).

## Quick start

```bash
pip install -r requirements.txt          # PyYAML, openpyxl; CairoSVG + python-pptx for PDF/PPT (Python 3.8+)
python3 -m aifabric examples/h100-1k.yaml -o out/h100-1k
python3 -m aifabric examples/h100-1k.yaml -o out/h100-1k --topology pdf --topology pptx   # + diagrams as PDF / PPT
python3 -m aifabric catalog              # list platforms and switches
python3 -m aifabric serve                # web UI on http://127.0.0.1:8080
python3 -m aifabric user add alice       # create a sign-in user (prompts for the password)
python3 -m aifabric serve --host 0.0.0.0 # web UI reachable from other machines (sign-in required)
python3 -m unittest discover -s tests    # tests
```

### Sign-in

The web UI asks for a sign-in as soon as the user file has at least one user. Users are kept in
`users.local.json` (git-ignored, PBKDF2-SHA256 hashes; override with `--users` or `AIFABRIC_USERS`):

```bash
python3 -m aifabric user add alice --display "Alice A"   # add (prompts twice for the password, min 8 chars)
python3 -m aifabric user passwd alice                    # reset a password
python3 -m aifabric user del alice                       # remove; their open sessions end on the next request
python3 -m aifabric user list
```

- With no users the UI stays open, but only on localhost: `serve --host 0.0.0.0` refuses to start unless a
  user exists or you pass `--no-auth`.
- Sessions are HttpOnly, SameSite=Strict cookies held in server memory (12 h sliding, or 30 days with
  "Keep me signed in"); restarting the server signs everyone out. Cross-origin POSTs are refused.
- 5 wrong passwords for one user from one IP lock that pair out for 5 minutes.
- Behind an HTTPS reverse proxy pass `--secure-cookie` (or send `X-Forwarded-Proto: https`).
- Behind a local reverse proxy the lockout uses the client address from its `X-Real-IP` header (trusted only
  when the request comes from 127.0.0.1 / ::1).

### Access requests and the admin page

New people never get a password by email; they get a one-time link and choose their own:

1. **Request access** (link on the sign-in page): name, work email, team, reason. Only the domains in
   `AIFABRIC_EMAIL_DOMAINS` are accepted; 5 requests per client per hour.
2. The admins (`AIFABRIC_ADMIN_EMAIL`) get an email with the request and a link to **/admin.html**.
3. An admin approves (or rejects, with an optional note) on the admin page. Approval creates the user (sign-in
   name = their email, role `user`) and emails a **set-password link** (72 h, works once). The page also shows
   the link to copy, so approvals work even with email off.
4. **Forgot password?** on the sign-in page emails a 2-hour reset link (the reply is the same whether or not the
   account exists).

The admin page also lists users: change role (admin / user), send a password link, disable (signs them out at
once) or delete. Admins cannot disable, delete or demote themselves, and the last admin cannot be demoted.
Users created before roles existed are admins. CLI equivalents: `user add <name> --email ... --role admin|user`.

Email goes through an SMTP relay without login; settings come from the environment (`/etc/aifabric.env` for the
service, see `deploy/aifabric.env.example`) or `serve` flags: `AIFABRIC_SMTP_HOST`, `AIFABRIC_SMTP_PORT`,
`AIFABRIC_MAIL_FROM` (default "AI Fabric Designer <first admin email>"), `AIFABRIC_ADMIN_EMAIL`,
`AIFABRIC_PUBLIC_URL` (base of emailed links) and `AIFABRIC_EMAIL_DOMAINS`. Check the relay with
`python3 -m aifabric mail-test you@example.com`. Requests are kept in git-ignored `requests.local.json`.

### Team deployment (systemd + nginx)

`deploy/` runs the UI as a service on port 80 for an internal team:

- `deploy/aifabric.service`: systemd unit; the app listens on 127.0.0.1:8080 only, restarts on failure and
  starts at boot. It reads mail and URL settings from `/etc/aifabric.env` (copy `deploy/aifabric.env.example`).
- `deploy/nginx-aifabric.conf`: nginx site on port 80 for the host name(s) -> 127.0.0.1:8080, passing
  `Host`, `X-Real-IP` and `X-Forwarded-Proto`. For HTTPS use `deploy/nginx-aifabric-https.conf` (see HTTPS below).

```bash
sudo cp deploy/aifabric.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now aifabric
sudo apt-get install -y nginx
sudo cp deploy/nginx-aifabric.conf /etc/nginx/sites-available/aifabric
sudo ln -s /etc/nginx/sites-available/aifabric /etc/nginx/sites-enabled/aifabric
sudo rm -f /etc/nginx/sites-enabled/default && sudo nginx -t && sudo systemctl reload nginx
sudo systemctl restart aifabric          # after pulling new code (user changes need no restart)
```

Edit `User`, `WorkingDirectory` and `server_name` for your host. A friendly name is a DNS CNAME to the host.

#### HTTPS

`deploy/nginx-aifabric-https.conf` serves 443 and redirects port 80 to `https://aifabric.supermicro.com`.
The host is on a private address, so the certificate comes from IT, not Let's Encrypt:

```bash
sudo mkdir -p /etc/ssl/aifabric && sudo chmod 700 /etc/ssl/aifabric
sudo openssl req -new -newkey rsa:2048 -nodes -keyout /etc/ssl/aifabric/aifabric.key \
  -out /etc/ssl/aifabric/aifabric.csr -subj "/CN=aifabric.supermicro.com/O=Super Micro Computer, Inc./C=US" \
  -addext "subjectAltName=DNS:aifabric.supermicro.com,DNS:us-d-hwsonic130.supermicro.com"
```

Send the `.csr` to IT (the key never leaves the host). Save what they return as `/etc/ssl/aifabric/aifabric.crt`
(server certificate first, then any intermediate CA certificates), then install the HTTPS site, set
`AIFABRIC_PUBLIC_URL=https://aifabric.supermicro.com` in `/etc/aifabric.env` so emailed links use HTTPS, and
restart. The session cookie is marked `Secure` automatically from `X-Forwarded-Proto`.

```bash
sudo cp deploy/nginx-aifabric-https.conf /etc/nginx/sites-available/aifabric
sudo nginx -t && sudo systemctl reload nginx && sudo systemctl restart aifabric
```

Each design run writes:

- `*-bom.xlsx`: Summary, BOM (with price formulas), SU / core / phase BOMs, port maps (SU 1), layout, cable
  lengths, BOM by network, per-network sheets (front-end, OOB, in-band), Cabling, Validation
- `*-design.md`: the design document
- `*-bom.csv` and `*-design.json`
- `*-portmap-nic-leaf.csv` and `*-portmap-fabric.csv`: the full back-end cabling plan with lengths
- `*-topology-<network>.svg`: the back-end diagram (below), tiered diagrams for front-end, OOB and in-band,
  and the hall floor plan
- with `--topology pdf` and/or `--topology pptx`: every diagram in one file. The PDF has an A3-landscape
  vector page per diagram after a cover page with the cluster summary. The PowerPoint deck (16:9) has a title slide,
  then one slide per diagram; each picture holds the SVG (vector in PowerPoint 2016 / 365) with a high-resolution
  PNG fallback. The web UI has the same two exports as **Topology (.pptx)** and **Topology (.pdf)**.
  Both need `CairoSVG` (plus the system cairo library) and `python-pptx`.

### Back-end topology diagram

One picture shows planes, scalable units and rails together:

- **Plane bands** (top): one coloured band per plane with its spines (and super-spines / pods at 3 tiers), and
  the leaf uplink pattern, e.g. "64 x 800G per leaf, 1 link to every spine of its plane".
- **SU blocks** (middle): the first SUs, "… N more" and the last SU (so a partial last SU shows its real size).
  Each block has one row of leaves per plane, one leaf per rail outlined in the rail colour, the shuffle layer,
  and the SU's racks with each NIC cage port striped in its rail colour. Curves in the plane colour run from
  each SU's leaves to its own plane's spines.
- **One node / compute tray** (bottom left): GPU -> NIC -> OSFP cage -> legs -> planes, so you can see which
  plane every NIC port reaches.
- **How to read it** (bottom right): colour key, SU size, leaves and spines per plane and in total, leaf port
  use, shuffle count.

Rack-scale platforms (GB200/GB300 NVL72, Vera Rubin NVL144, Helios) call a node a **compute tray**
(`node_term` in `platforms.yaml`) in diagrams and port maps.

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
oob:      {scheme: tiered}          # flat: {scheme: flat, leaf: SSE-G3748, agg: SSE-F3648}
spares:   {optics_pct: 5, cables_pct: 2, switch_per: 20}
```

More options (all optional):

```yaml
backend:
  uplink_speed: 800               # auto | native | match | a speed, e.g. 800 = 1.6T ports as 2 x 800G
  shuffle_form: trunk             # cassette (patch panels + jumpers) | trunk (shuffler trunk cables, no patch racks)
frontend:
  leaf_scope: su                  # su (default, back-end SU based: leaves per SU, racked with it) | cluster (port optimized)
  service_leaves: dedicated       # shared | dedicated (storage and control nodes on their own leaf pairs)
  edge_routers: 2                 # border leaf -> edge router links (edge_links_per_border, edge_speed)
oob:
  scheme: tiered                  # tiered (default) | flat
  compute_access: auto            # auto: rack-integrated on rack-scale systems, SSE-G3850 per rack otherwise
  compute_agg: SSE-C4632SB        # 2 x 100G dual-homed per compute rack (MC-LAG pair)
  network_access: SSE-G3850       # one per network rack (network_access_per_rack)
  network_agg: SSE-C4632SB
  core: SSE-C4632SB               # more aggregation switches than core ports -> distribution pairs (dist)
inband: {enabled: true, access: SSE-F3648, agg: SSE-C4632SB, core: SSE-C4632SB, uplinks_per_access: 2}
network_racks: {leaf_rack_switches: 10, core_rack_switches: 16}   # per-rack switch limits
layout: {usable_ru: 48}
```

With `oob.scheme: tiered`, the network-rack access switch count follows the real number of network racks from
the hall layout. A `compute_access` that is not a catalog switch is listed as an "Infrastructure" BOM line
(supplied with the rack) so its uplink optics are still counted. With a catalog `compute_access` (SSE-G3850 on
server racks) the switch and its BMC patch cords are in the BOM. The whole OOB path is QSFP28 100G (25G lanes),
so a cluster whose aggregation switches outnumber the core pair's ports gets a distribution tier of SSE-C4632SB
MC-LAG pairs instead of a bigger core.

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
  | Helios | 2 x Vulcano 800G (2 NICs per 1.6T OSFP cage; a GPU's 2 NICs in 2 different cages) | 2, 4, 8 | 1 / 2 / 4 planes (800G / 400G / 200G) |
  | Helios, 3 Vulcano per GPU | 3 x Vulcano 800G (12 per tray on 6 cages; a GPU's 3 NICs in 3 different cages) | 3, 6, 12 | 1 / 2 / 4 planes (800G / 400G / 200G) |

  Helios offers both NIC builds (web UI: Cluster > **Back-end NICs / GPU**; YAML:
  `cluster.overrides.backend_nic.count: 12`). The 3-NIC build is a `variants` entry on the platform's `backend_nic`
  and gives 3 plane groups: cage c serves group c % 3 (OSFP1 + OSFP4 -> group 1, OSFP2 + OSFP5 -> group 2,
  OSFP3 + OSFP6 -> group 3), and each rack still has 4 rails (one per GPU position).

  Every other multiplane platform has 2 port groups per GPU. Planes = 2 x legs per port, and a NIC port fans out
  to at most 4 planes (4 planes -> 2 leaves per port, 8 planes -> 4 leaves per port). When two ports share
  a cage, the transceiver is counted once per cage (e.g. one OSFP 1.6T 2xDR4 carries both ports' legs).

  Any other plane count is rejected. A split is also rejected when the per-plane speed falls below one SerDes lane.

- **hybrid**: NIC groups x port split. For example, Helios with 2 Vulcano per GPU: 2 NIC groups x 4 x 200G = 8 planes.
  Every GPU still has a leg in every plane.
- **nic**: the node's NICs are distributed across planes, e.g. Helios with 2-3 NICs per GPU.
  In auto mode this is only used when every GPU still gets a NIC in every plane.
  Explicit rail-only splits are allowed but come with a warning.

A single rack of a rack-scale system (NVL72, NVL144, Helios) gets **no back-end fabric**: all its GPUs share one
scale-up domain, so there is no east-west scale-out traffic. The design notes say so, and the back-end NICs stay
unconnected until a second rack is added.

### Scalable units (SU)

One SU per plane = one leaf per rail, serving as many nodes as a leaf has downlinks at the per-plane speed.
With `su.align: rack` (the default), the SU rounds down to whole racks. You can force a size with `su.racks_per_su`.
With no size set, 72-GPU racks (GB200/GB300 NVL72, Vera Rubin NVL144, Helios) below 96 racks default to a
**3-rack SU** (when 3 racks fit the leaf); from 96 racks the SU fills the leaf as in the table below. 96 racks is
where 3-rack SUs fill a 2-plane, 2-tier fabric, so smaller clusters usually come out as 2 planes.

| Platform, switch | Planes | SU | Leaf ports used | Max GPUs at 2 tiers |
|---|---|---|---|---|
| B300, SSE-T8164 | 2 x 400G / 4 x 200G | 16 / 32 racks (64 / 128 nodes) | 100% | 8,192 / 32,768 |
| GB300 NVL72, SSE-T8164 | 2 x 400G / 4 x 200G | 3 / 7 racks | 84% / 98% | 6,912 / 32,256 |
| Vera Rubin NVL144, SSE-T8264S | 2 / 4 / 8 | 3 / 7 / **14** racks | 84% / 98% / 98% | 6,912 / 32,256 / 129,024 |
| Helios, SSE-T8264S (96+ racks) | 2 / 4 / 8 | 3 / 7 / **14** racks | 84% / 98% / 98% | 6,912 / 32,256 / 129,024 |
| Helios 3 NICs/GPU, SSE-T8264S | 3 / 6 / 12 | 3 / 7 / **14** racks | 84% / 98% / 98% | same as 2 / 4 / 8 |

`backend.uplink_speed`: `native`, `match` (break uplinks out to the endpoint speed), a speed such as `800`, or
`auto`, which tries native, every breakout speed in between and the endpoint speed. Among options with the same
tiers, switches and optics, the one with fewer fibers and harnesses wins.

Leaf uplinks on a **part-filled leaf** (a small plane, or the 3-rack SU default below 96 racks) are sized **1:1 to
the downlinks actually used** (at `backend.oversubscription`, default 1.0), not to the whole uplink half of the
switch: 36 x 800G down -> 18 x 1.6T up; 54 x 800G down -> 54 x 800G up. A leaf its SU fills (95% or more of its
downlinks, e.g. 7-rack SUs with 126 of 128 x 400G used) keeps the **whole uplink group** for scale: 64 x 800G to 64 spines, as in
the Supermicro Helios reference. The spine count is the fewest that divides the uplink count, so every leaf has
equal links to every spine.

With `planes: auto`, Helios and Vera Rubin use **2 planes up to 96 racks** (3-rack SUs), 4 planes up to 224 racks,
and above 224 racks **8 planes**, keeping every plane at 64 spines or fewer (2-tier up to 448 racks, then 3-tier pods). Asking for 4 planes explicitly
still gives 4 planes of 128 spines when the cluster needs it.

Every run lists the **plane options** it considered: tiers, switches, optics, max GPUs at 2 tiers, and lane compatibility.
It also prints a **switch comparison** of the best design on SSE-T8164 vs SSE-T8264S vs SSE-T8264C.
Front-end and storage fabrics use **100G-SerDes switches only** (SSE-T8164, SSE-T8196, SSE-T8032): every
front-end NIC (BlueField-3/4, Pensando Salina) runs 100G lanes, so the 200G-lane TH6 SSE-T8264S / SSE-T8264C is
rejected as a front-end or storage leaf or spine. They size every leaf's uplinks 1:1 with its own load. Leaf-spine links run at the
native uplink speed or a breakout of it, **never below 400G**. A 2-tier fabric has **at most 64 spines**; when the
leaves do not fit on that, it grows to 3 tiers:

- **Fully populated pods.** Compute leaf pairs fill pods of as many leaves as the pod spines have downlinks
  (spines per pod = the leaf's uplink count, at most 64). Storage, control and border leaves sit in a
  **services pod** with one spine per super-spine plane.
- **Super-spine planes.** Every spine sends one link to every super-spine of its plane, carrying its full
  downlink bandwidth (non-blocking); a plane has at most 64 super-spines. The pod spines are split into
  contiguous blocks, one per plane (spines 1-16 -> plane 1, 17-32 -> plane 2), and services spine j joins
  plane j. The fewest planes whose super-spine ports fit every pod are used.
- Example, 224 Helios racks (SSE-T8164): 4 compute pods of 56 racks, 32 leaves (32 x 800G up) and 32 spines
  each, a 2-spine services pod, 2 planes x 64 super-spines; each spine 32 x 800G down, 64 x 400G up.

The front-end diagram draws the super-spine planes, the pods (with their racks) and their spines.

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
  phases:                         # each phase in SUs, racks or nodes; anything left becomes "Remaining build-out"
    - {name: Day-1, sus: 1}
    - {name: Expansion 1, racks: 14}
    - {name: Expansion 2, nodes: 36}
  # or: unit: racks, initial: 10, step: 4   (unit = sus | racks | nodes | gpus; web UI: Growth > Grow by,
  #  where HGX / OAM server designs grow by SU, GPU node or GPU and rack-scale platforms by SU or rack)
  # GPUs round up to whole nodes; a Day-1 bigger than the whole cluster is an error, not silently trimmed
```

Racks and nodes do not have to fill an SU. The phase that starts an SU buys all of that SU's back-end
leaves (so later phases only plug in), while NIC optics, compute-side cables and per-rack OOB items follow the
racks and nodes actually deployed. The phase plan shows SUs, racks and nodes added and the running totals.

`growth.view: N` (web UI: Growth > **Show results for**, e.g. "Day-1 only" or "Day-1 through Expansion 2") shows the
summary, BOM, topology diagrams and every download as built through phase N. Spines and core stay at the full
build; a green "Phase view" strip marks the diagrams and SUs not yet built are faded. `growth.view: "N only"`
(web UI: e.g. "Expansion 1 only") shows just what phase N adds: its racks, nodes, leaves, optics and cables, with
spares on those quantities; spines, core and common items are Day-1 purchases, so they appear only in "Day-1 only".
Its diagrams fade SUs from earlier and later phases. The Growth tab always lists every phase.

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
spines `P<plane>-S<nn>`, nodes `R<rack>-N<slot>` (compute trays `R<rack>-T<slot>`). By default NIC port i belongs
to plane group i % G and rail i // G. Leg l of a group-g port goes to plane g*S + l (G = NIC groups, S = port split).
Platforms can change this with `backend_nic.cage_map` (see `nic_slot()` in `aifabric/portmap.py`); Helios uses
`paired`, below. For Helios the `nic` column is the NIC number in GPU order and `nic_port` its cage and port
(e.g. `NIC3`, `OSFP1/2`).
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

`backend.shuffle_form: trunk` builds the same shuffle into a pre-terminated **shuffler trunk cable** that runs
from the NIC cages straight to the leaves: no patch racks and no jumpers. The BOM lists the trunks by standard
length (e.g. `Shuffler trunk cable 2x2 (...), 10 m`); Helios needs 4 per compute tray at 4 planes.

## Hall layout and cable lengths

Each design models a data hall to turn the port map into orderable cable lengths:

- **Rows:** one SU per row, split into rows of up to `max_racks_per_row`. Each SU has a network group at the row
  end or middle: shuffle/patch racks (4 cassettes per RU; none with trunk cables), then SU leaf racks holding the
  SU's back-end leaves and, with `frontend.leaf_scope: su`, its front-end leaves, spread evenly
  (`network_racks.leaf_rack_switches` per rack).
- **Core rows:** back-end spines and super-spines, front-end spines and service leaves, storage, in-band and OOB
  aggregation / core switches (`network_racks.core_rack_switches` per rack, `layout.usable_ru` per rack).
  By default a core row holds as many network racks as fit in the longest compute row
  (`layout.core_racks_per_row: auto`, or a number).
- **Rack widths:** network racks are `rack_width_m` (0.6 m); compute racks can differ with `compute_rack_width_m`.
  Helios defaults to 1.2 m (double-wide ORv3), so an SU row is 7 x 1.2 m + 2 network racks = 9.6 m and its core
  rows hold 16 network racks. Positions, cable lengths and the floor plan use the real widths.
- **Cable length:** overhead-tray route (|dx| + |dy|) plus rise/drop plus slack, rounded up to a standard length
  (1, 2, 3, 5, 7, 10, 15, 20, 25, 30, 40, 50 ... m).

```yaml
layout: {rack_width_m: 0.6, compute_rack_width_m: 1.2, rack_depth_m: 1.2, aisle_m: 1.2, max_racks_per_row: 24,
         core_racks_per_row: auto, network_position: end, vertical_m: 3, slack_m: 2}
```

Outputs:

- Back-end jumper BOM lines split by length (e.g. `MPO-12 APC SMF jumper (Type-B), 15 m`).
- Length columns in both port-map CSVs (exact and standard length; NIC->shuffle and shuffle->leaf separately).
- Excel sheets Layout, Rack elevations and Cable lengths.
- A floor-plan SVG, and a Layout tab in the UI.

Front-end, storage, OOB and in-band cables still say "length per floor plan".

## AMD Helios reference architecture

Picking `mi450-helios` applies the Supermicro Helios reference design (140 racks, 4 planes, SSE-T8264S).
`examples/helios-140rack-4plane.yaml` spells it out; the platform defaults alone give the same result.

**Compute tray** (18 per rack, 4 x MI455X): each GPU owns the 2 adjacent Vulcano 800G NICs, and each NIC goes to
the adjacent 1.6T OSFP cage, so a GPU's 2 NICs sit in 2 different cages (fault tolerance). Each cage serves one
plane pair; each 800G port splits 2 x 400G, one leg per plane:

| Cage | Port 1 | Port 2 | Planes |
|---|---|---|---|
| OSFP1 | GPU1 NIC1 (rail 1) | GPU2 NIC3 (rail 2) | 1, 2 |
| OSFP2 | GPU1 NIC2 (rail 1) | GPU2 NIC4 (rail 2) | 3, 4 |
| OSFP3 | GPU3 NIC5 (rail 3) | GPU4 NIC7 (rail 4) | 1, 2 |
| OSFP4 | GPU3 NIC6 (rail 3) | GPU4 NIC8 (rail 4) | 3, 4 |

At 8 planes, OSFP1/3 feed planes 1-4 and OSFP2/4 feed planes 5-8.

| Network | Design |
|---|---|
| Back-end | SU (rail pod) = 7 racks; 4 leaves per plane per SU, 20 SUs -> 320 leaves + 256 spines (SSE-T8264S). Leaf: 32 x 1.6T down as 4 x 400G (126 used), 32 x 1.6T up as 2 x 800G -> 1 x 800G to each of 64 spines per plane. 2x2 shuffler trunk cables, 4 per tray (10,080) |
| Front-end | Salina DPU 2 x 400G per tray (storage + management). 4 SSE-T8164 leaves per SU (63 x 400G down, 64 x 400G up), 64 SSE-T8164 spines, border / storage / control leaf pairs, 2 edge routers |
| OOB (tiered) | OOB switch built into each Helios rack, 2 x 100G dual-homed -> 10 SSE-C4632SB (5 MC-LAG pairs); one SSE-G3850 per network rack, 2 x 100G -> 6 SSE-C4632SB; every agg 1 x 100G to each of 2 SSE-C4632SB core (MC-LAG pair) |
| In-band | 10G per tray -> 53 SSE-F3648 -> 4 SSE-C4632SB aggregation -> 2 SSE-C4632SB core |
| Racks | 2 network racks per SU (16 back-end + 4 front-end leaves), 16 back-end spines per core rack (48 usable RU) |

Open items: the reference deck shows 90 SSE-G3850 OOB access switches, while the tool places one per network rack;
SSE-T8264S is catalogued as 3 RU, so 16 spines per rack needs 48 usable RU.

## How the back-end is sized

1. `endpoints/plane = nodes × NICs/node ÷ planes` (NICs/node must divide evenly into the planes).
2. The leaf splits into downlinks and uplinks by the oversubscription ratio.
   Downlinks use breakout to reach the NIC speed, e.g. one TH5 800G port serves 2 × 400G.
3. Rail-optimized: one scalable unit (SU) = *leaf downlinks* nodes, and each rail gets its own leaf in each SU.
   Small clusters pack several rails onto one leaf.
4. A part-filled leaf gets uplinks matching the downlinks in use (1:1 at the requested oversubscription); a leaf
   its SU fills (95%+ of downlinks) keeps the whole uplink group for scale. The spine count is the smallest that divides the uplinks
   evenly (equal links per leaf–spine pair).
   A plane that doesn't fit 2 tiers moves to 3 tiers (pods + super-spine groups).
5. The design is validated: plane balance, port radix, bandwidth conservation, NIC optics = NIC ports, and optics lane compatibility.

## Layout

```
aifabric/
  catalog.py     catalog loading, port groups, breakout rules
  clos.py        leaf/spine/super-spine sizing (pure arithmetic)
  optics.py      link group -> transceivers, fibers, shuffles / trunks, AOC/DAC
  design.py      orchestration (all five networks), BOM consolidation, spares, validation
  growth.py      SU geometry, phases, SU / core / phase BOMs
  portmap.py     back-end port maps, NIC slot mapping, self-check
  layout.py      hall layout, rack elevations, cable lengths
  export/        xlsx, markdown/csv/json, svg
  server.py      stdlib HTTP server + JSON API for the web UI
  cli.py
  data/          switches.yaml, platforms.yaml (incl. config_defaults), prices.yaml
web/             single-page UI (index.html, app.js, style.css)
examples/        Helios 140-rack 4-plane (Supermicro reference), Helios 8-rack 2-plane, Vera Rubin 56-rack phased (growth),
                 Vera Rubin 64-rack on TH6-S (MPO-12) and TH6-C (MMC-16), H100 1K, B300 8K 4-plane, GB300 16-rack (TH5),
                 MI355X 2K
tests/
```
