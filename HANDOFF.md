# Lares / RoyVa handoff (the single handoff file)

One file for everything: the household assistant (Lares, repo name RoyVa) and the img_video agent (pictures + narrated video on the shared 3090 box). Cleaned up 2026-11-30: the archives and the old bug write-ups moved to `docs/handoff-archive.md`; section 0.0 and the B0.6 bug board are current as of 2026-11-30. Replaces the older `HANDOFF.md`, `BUGS.md` (now A2), `NOTES.md` (A3), `docs/handoff-log-2026-11.md` (A4), `docs/handoff-2026-11-11-image-and-agents.md` (A5), `docs/handoff-img-video-agent.md` (B1) and `docs/video-gen-optimization-handoff.md` (B2); the old files are still in git history. Component READMEs stay next to their code (`gateway/README.md`, `agents/img_video/README.md`, `mcp/ha/README.md`, `docs/oauth-relay/README.md`).

**How to read it.** Part 0 and the "Current state" sections are the up-to-date picture. Everything under "Archive" and the dated logs is history, kept verbatim: where an old entry conflicts with a newer one, the newer one wins (the img_video log says so itself where it matters). Labels in the logs: measured = seen in a log or output, inferred = reasoned from measurements, unverified = a hypothesis nobody tested.

| Part | Contents |
|---|---|
| 0 | 0.0 where we stand (2026-11-30), resume in two minutes, new-machine setup, standing owner rules, product direction |
| A | Lares / RoyVa: A1 current picture. A2-A5 (bug log, dev notes, session logs, image skill) are in `docs/handoff-archive.md` |
| B | img_video agent: **B0 current state, with the B0.6 BUG BOARD (fixed / open) - start here**, B0.7 latent bugs, B0.8 evidence, B0.9 settled measurements, B0.8a the suite by shape. B0-old, B1, B2 and the dated entries of 2026-11-23..27 are in `docs/handoff-archive.md` |

## Part 0. Start here

### 0.0 WHERE WE STAND (end of 2026-11-30; read this first)

**Code state.** Commits `ba1fb10` (2026-11-29: writer told the shot's place, cast limit, action cut, aspect, 5000 cap) and `b737fec` (2026-11-30: framing lock, continuous voice, narration ledger, motion cut, two-pass encode). 511 agent tests pass. The full list of what is fixed and what is open is the **BUG BOARD in B0.6** below; the long write-ups of every old bug moved to `docs/handoff-archive.md`.

**What changed on 2026-11-30, with evidence:**
- **Fixed set keeps one framing** (`filmset.lock_framing`): the news videos (male and female) came out with every shot in one framing (medium), 7/7 keyframes clean, 12.2 and 11.7 min per video (director 124 s, pictures 164-219 s, clips 327-329 s). The owner's earlier complaint was a jerk between clips; the lock removes framing changes, but camera drift inside Wan clips was not measured.
- **Narration pauses** (owner: "narration is horrible, too many pauses, incomplete narrations"): measured on the female news video, 12 s of 32 s were silent and the last line (4.2 s) started at 28.6 s of a 32.3 s video, so it was clipped; the one-minute tale was 45% silent. Cause: one TTS clip per shot, each line placed at its own shot. Fix `video.flow_starts`: a line follows the previous after 0.25 s, never starts more than 3 s before its own shot, speaks up to 15% faster rather than lose its end. Result on the next one-minute video: 26% silent, longest gap 2.1 s, no line run-on note.
- **Repeated narration** (owner: "too much duplication"): not a regression (about 3 of 20 jobs on 2026-11-29 had near-identical lines too). Built a feedback loop in `director.py`: each shot returns a `point`; the next shot's prompt lists what was told and what is left (`ledger_text`); `narration_novelty` 0.4 re-asks a line that adds nothing new (twice, then it stands); `min_narration_share` 0.7 asks for fuller lines. Text-only test over 6 topics (13 shots each, director only, local LLM, no 3090): near-repeat pairs 12 -> 3, lines under 40 characters 28 -> 3, average line 45 -> 68 characters. Not yet heard end to end on a full video with the voice.
- **A one-minute video failed** on "motion needed, at most 300 characters" (the 300 was a 500-era limit). Motion limit now 500, cut at a sentence end instead of failing the job.
- **File size.** Telegram's cloud API takes at most 50 MB: a 64.7 MB probe sent through the bridge's own `sendVideo` was refused with HTTP 413 (2026-11-30). The 48 MB cap stays. A 60 s video is about 80 MB raw; it is re-encoded to fit (the owner found the first re-encode "pretty bad"): now two passes at a slow preset (+0.3 dB at equal size; at 60 s only about 6 Mbps fits, so that is the real limit). Options not taken: a local Bot API server (limit 2 GB) or sending long videos in two parts.
- **One-minute run for reference** (13 shots, job `20261130-085726`): 28.7 min wall, director 245 s, pictures 745 s (13 keyframes: 9 clean, 1 simplified, 3 published with problems), clips 650 s, voice 70 s; a re-asked shot writer costs 10-24 s per shot.

**Working rules that bit** (all in 0.3): every test through Telegram; inject the owner's EXACT words from `runtime/gateway/traces.jsonl`; the 3090 box is the owner's son's computer (online classes: ask before any GPU or CPU-heavy run); the director-only runs use the LOCAL llama-server (127.0.0.1:8000), not the box; `pkill -f` kills your own shell; never run CPU inference on the box. Background runs started by Claude were denied twice, so the owner starts them (`! bash ~/pt.sh`-style wrapper scripts, one command, no line wraps).

**Next, in the owner's order of interest:** see the bug board. First the owner's own list: end-to-end voice check of the ledger on a full video; broken-but-passed keyframes with retries that change the prompt; fail-fast.

### 0.1 Resume in two minutes
1. Start `claude` in `~/RoyVa` and say "resume from HANDOFF.md".
2. Arm the Telegram listener under Monitor: `~/RoyVa/scripts/claude-inbox-watch.sh` (30-minute cap; re-arm on every expiry). It replays anything missed.
3. Check health: `scripts/royva-status.sh` (every line `ok`; the last line goes DOWN when the running process is older than the last commit, which means: run deploy).
4. Replies to the owner go through `scripts/notify.sh "text"`. Keep them short. Owner replies land in `runtime/claude/inbox.jsonl`.
5. Before restarting anything: `scripts/check.sh`. To load changes: the owner runs `scripts/deploy.sh` (checks, then restarts opencode -> gateway -> bridge, waits for health). Claude cannot run `systemctl`, `sudo`, `gh repo create`, and its own ssh to the box was denied: the owner runs those (one `!` command per message).

### 0.2 Setting up on a new machine (machine-specific files are NOT in git; the repo is public)
Hostnames, usernames and absolute paths live in gitignored files. After cloning, create:
1. `cp scripts/remote/box.env.example scripts/remote/box.env`, fill in `BOX_USER`, `BOX_HOST`, `BOX_HOME` (the 3090 box). Every ssh script in `scripts/remote/` sources `_box.sh` and stops with a clear message if `box.env` is missing. Scripts that run ON the box (fed through `ssh ... bash -s`) must NOT source it.
2. `agents/img_video/config.local.toml` with `[comfy]` and `url = "http://<box>:8188"`. It overrides the placeholder in `config.toml`, key by key.
3. `bash scripts/render-config.sh` renders `config/opencode.json` from `config/opencode.template.json` (`@HOME@` becomes `$HOME`); `scripts/env.sh` does it if the file is missing. Edit the template, never the generated file.
4. `lares.toml` (copy `lares.example.toml`) for household and deployment values.
Then run `scripts/check.sh`. Checked 2026-11-19: it passes (322 gateway, 88 bridge, 20 wrapper, 68 agent tests, doors check). The ssh scripts were syntax-checked, not run, after the change.

### 0.3 Standing owner rules (all still apply)

- **FIRST CHECK WHEN PICTURE QUALITY DROPS (owner rule, 2026-11-25): is the full prompt reaching the 3090?** **Second check (2026-11-26): is our own prompt corrupted?** grep the job log for "left out to fit", "rewritten shorter" and "prompt repaired" (the composer can drop the style or squeeze a character line to its name when too many fixed words compete for the 1000 characters). Before touching any code, read ComfyUI's own history (`comfy._call(base, "/history?max_items=10")`, the stored `TextEncodeQwenImage21` prompt) and compare its length with what the agent sent (`runtime/gateway/prompts_sent.jsonl`, job items). Director prompts are 650-1000 characters; a stored prompt stuck near 495 means the box guard is at 500 again (fix: `! bash ~/RoyVa/scripts/remote/prompt-guard-set.sh`). Check again after EVERY ComfyUI restart. Reason: on 2026-11-24/25 a plain restart silently put the guard back to 500, every director prompt lost its setting, style and no-text clause, the photo backgrounds won, and a day went into wrong fixes (cut-outs, chaining tweaks). Proof: Paris run 5 (job 20261125-155114, plain night photo, NO cut-out, chaining on) with full 941-character prompts gave pictures the owner called "awesome" / "beautiful".
- **REVIEW THE EXISTING CODE FIRST (owner rule, 2026-11-25).** Before introducing any change, go through the code and see what we already have; never rely on memory of it. Read the files that already do the job (the director's analysis, composer, photo handling and fixed-set logic, the gateway's intents, the wrappers) and reuse or extend them. Write new code only for what does not exist, and say in the commit which existing piece was checked. Reason: on 2026-11-23..25 a second planner and a second photo handling were written for the `take` path while the director path already had them (cast and looks, per-person photo tags, "as few photos as cover everyone", the `set` decision, intent and kind); the new copy was weaker, and moving Telegram videos to it caused the face and likeness regression. Check before building: grep for the concept, read the module that owns it, read the matching entry in this file and the git history of that area.
* **Prompt ceiling is 5000 characters, on both sides (owner, 2026-11-29: "we should be able to send and receive 5000"; first set 2026-11-26 after a 1000-4000 ramp with no trip).** `agents/img_video/config.toml` `hard_prompt_chars = image_prompt_chars = 5000`; box guard `prompt_length_guard.py` default `COMFY_MAX_PROMPT_CHARS` 5000. **Every older "500" / "1000" ceiling in this file is SUPERSEDED**; the 500 rule below at "OWNER RULE ... 500" and the 500/1000 entries in B1 are history. Never add a door that skips the guards. Verified 2026-11-29 by reading ComfyUI's own history over HTTP: the last 10 stored prompts are 939-981 chars, uncut, so the box is NOT at 500. **CONFIRMED 2026-11-29 19:29 by the owner running `prompt-guard-verify.sh`:** the box log shows `"max": 5000`, a 2004-char probe passed whole (`was` 2004, `sent` 2004), and the container logs "no string input over 5000 characters reaches a graph". My own ssh to the box is denied, so the owner runs the verify.
* **Do not break RoyVa's existing functionality.** Build on top; changes are additive or confined to image/video. Before changing a shared piece (intent text, router, gateway, bridge, tool registry): check what else it affects, run the tests and routecheck, and report what was touched.
* **ComfyUI starts from the striped disk** (`/dev/md127` at `/mnt/models`, read-only in the container at `/data/models`); `comfy-up-default.sh` delegates to `comfy-up-stripe.sh`. New model files must be synced to the stripe (`stripe-sync-apply.sh`).
* **Notify the owner (`scripts/notify.sh`) before using the 3090**; one job at a time; send nothing when it is down.
* **Plan before implementing; keep this file updated every few steps**, not only at the end. Record owner instructions here the moment they are given.
* **EVERY end-to-end test goes through Telegram** (`cd ~/RoyVa && . scripts/env.sh && node tests/enqueue.mjs "label" "prompt"`); test runs start from a fresh job, never resume. NEVER run `python3 -m img_video run ...` for a test the owner should see: it only writes files to disk, delivers nothing, and bypasses the real gateway/bridge handler (on 2026-11-29 a 30 s Sherlock test was run that way and the owner got no video; owner: "Always remember to run tests through telegram"). The stage tools (`tests/stagerun.sh`, `--stop-after`) are for internal checks that deliver nothing. If a result was made outside Telegram, ask, then send the exact file.
* **Test-injection and the box (2026-11-29/30).** Inject a test through the bridge hook (`runtime/inject/*.json`, `{label,text,as:'royva',file?}`) with the owner's EXACT words copied from `runtime/gateway/traces.jsonl`, never the chat model's rewrite in a job's `state.json`: a rewritten news request lost the word "video", was routed to the picture-set tool and started no job. **The 3090 box is the owner's son's computer** (online classes on Zoom): ask before any GPU or CPU-heavy run and never start a batch without checking. The director-only checks (`--stop-after direct`) use the LOCAL llama-server and do not touch the box.
* No per-prompt or per-household hardcoding; facts come from Home Assistant or deployment config. No policy / enabled-skill / routing changes without asking.
* Commit only when the owner asks. Replies are short; label numbers measured vs estimated; the owner dislikes assumptions and self-contradiction; an ambiguous reply is not approval.
* Phase 2 (remote-model escalation and learning) is parked.

### 0.4 Product direction (owner, 2026-11-19; NOT started, no decisions made, nothing to build now)
The owner wants to make a PRODUCT out of this ("whatever we are building is coming together beautifully"). The core of the product is the **intent engine and routing**: understanding what a person asks and sending it to the right capability, with the right tools, permissions and context. **Everything else comes as skills**: for example the ComfyUI workflows (pictures, video, photo-of-a-person, music later), home control, mail, media playback. Recorded as the owner's intent so later sessions design toward it; do not start on it unless the owner asks.
What exists today that the product would be built from (facts from the code, not plans): the gateway's intent registry (`gateway/registry/intents/*.json`: description, examples, negatives, per-intent profile with tools, context, steps, style text, scope) and tool catalog (`gateway/registry/tools.json`: risk, scope, approval); the router chain (9B model with few-shot examples, then a 4B model, then keyword rules, fail-closed) plus deterministic rules in code (`router.video_not_pictures`, `is_video_turn`, scope/identity restrictions); per-session tool grants over a deny-everything base agent; general mode for requests no intent covers; the approval flow (Approve/Deny); skills as MCP servers (`mcp/*`) and agents (`agents/img_video`). The product name Lares was chosen earlier (see the memory notes; renames were deliberately deferred).
Open questions for when the owner picks this up (mine, not decisions): how a new skill is described and registered (an intent entry + tools + a style text today, edited by hand); how routing is evaluated and kept honest as skills grow (`tests/regress_cases.json`, the route suite, a fresh held-out set is still missing); where per-household facts live (they are in `lares.toml`, gitignored, and in Home Assistant, never in code); multi-user scopes.

## Part A. Lares / RoyVa

### A1. Current picture

#### 1. What RoyVa is
A household assistant. The owner talks to it on Telegram; it controls Home Assistant devices, reads/tidies Gmail, searches the web, answers from home history, and (new) can attempt things no skill covers.

```
Telegram -> bridge (bridge/bridge.mjs, node)
              POST /v1/session, /v1/route   -> gateway (gateway/royva_gateway, FastAPI :8300)
                 router (9B -> main 35B -> keyword) picks an intent -> tool grants (allow|ask) + context
                 no intent / unbuilt intent  -> GENERAL MODE (all tools the user may use, writes behind approval)
              runs the turn in OpenCode v2.2.5 (:49380) -> proxy :8100 -> llama.cpp Qwen3.6-35B-A3B Q8 (:8000)
              MCP tools: home-assistant, ha-history, ha-entity-history, ha-speakers, ha-routines, gmail(+tidy per mailbox),
                         ha-api (ha_read / ha_write), machine (run / run_approved / remote_run / remote_run_approved)
```
Ports: model 8000, router 9B 8203, proxy 8100, OpenCode 49380, gateway 8300. Services are systemd USER units (`systemctl --user ... royva-{opencode,gateway,bridge,proxy,router-9b}`); the model server `evo-llamacpp-agent` is separate.

#### 2. State at hand-over
Everything is committed on `main` and pushed to the public GitHub repo (see section 7). Gateway 249 tests, bridge 40 tests, undefined-name checks clean.
Only uncommitted file: `config/opencode.json` carries generated dummy Gmail entries (`gmail-u-dummy`, `gmail-tidy-u-dummy`), left out on purpose. The dummy account is still in `runtime/gateway/gmail/accounts.json`; remove it with `scripts/royva-gmail` (check the subcommand), then `git checkout config/opencode.json`.

Built this session (all with tests):
| Area | What |
|---|---|
| Follow-ups | A reply in the same session gets "the previous turn acted on ..." read back from the session's own tool calls (`gateway/royva_gateway/scope.py`). New standalone messages start a new session and inherit nothing. |
| Home control rules | More than one device -> list them and wait for the owner's OK; protected devices (`ROYVA_PROTECTED_DEVICES`, now the Linux box named in `scripts/env.sh`, it hosts Home Assistant) never bundled and always asked first; state re-read after bulk changes; floor requests use ONE unfiltered query. **These are prompt rules, not hard blocks.** |
| General mode | `gateway/royva_gateway/general.py`. Replaces the old "I can't do that yet" refusal. Gap still logged (`missing` in `runtime/gateway/traces.jsonl`). |
| HA API door | `mcp/ha/ha_api.py`: `ha_read` (reads only; filter with `contains`/`fields`/`limit`) and `ha_write` (always asks). Lets RoyVa assign areas, rename, write automations. No automation validator exists. |
| Machine door | `mcp/machine/machine.py`. Reads run in a read-only bubblewrap sandbox (no network, clean env, secret files hidden by name pattern, own pid namespace); writes need approval via `*_run_approved`. Remote hosts: `ROYVA_REMOTE_HOSTS` (now `<user>@<box>`, `bwrap` confirmed there). `crontab -l`, `systemctl [--user] list-timers --all` and one `ps` listing run unsandboxed by exact match. Log: `runtime/gateway/machine.log`. No sudo. |
| Approvals | Inline Approve/Deny buttons; `/approve` `/deny` in the menu; Deny now STOPS the run. Arbitrary-power tools show the whole call (never truncated, never batch-approved). Device/area/entity names come live from Home Assistant (`/v1/resolve-ids`); an unmatched id disables Approve (button and typed). |
| Stop / steer | A ⏹ Stop button sits on the "Processing" status message (same effect as `/stop`); replying to any message of a running request steers it and gets an immediate 👀 reaction. Not live-verified. |
| Loop guard | `bridge/guard.mjs`: stops only a stuck run (same call 3x, 4 failures in a row) or at 25 rounds / 80 calls. The old 6-round cap is gone. |
| Footer | Replies end with the all-time token line only. |
| Checks | `tools/undefined_names.{py,js}` + `scripts/check.sh` catch missing imports (a missing import shipped once and broke every request). |

Scopes: `runtime/gateway/users.json`. Owner = `"*"`. The two doors are tool scope `admin`: owner only. Invited household members get the existing skills, not the doors.

#### 3. Not live-verified (be honest about this)
The owner said things look good after deploying, but Claude did not itself run these end to end. Confirm with `node tests/enqueue.mjs "label" "prompt"` (mirrors into the owner's chat, runs the real handler):
* general mode + `machine_run` ("how much memory is free?"), `crontab -l` path, remote read on `<box>` (never run; quoting is unit-tested through a local shell).
* `ha_write` approval showing live names; Deny stopping the run; the Approve/Deny buttons on a permission request.
* floor query (one call), loop guard on a long legitimate job, `/v1/resolve-ids` against the real Home Assistant.
* Prompt-rule behaviour on the 35B model (models can ask in text instead of calling `ha_write`; this happened once and the prompt was changed).

#### 4. Standing rules from the owner
* Only Gmail trash/archive asks approval, plus what the owner explicitly added: multi-device changes, the protected device, `ha_write`, `*_run_approved`.
* **Never change user-visible behavior (policies, enabled skills, routing) without asking first.** No hardcoded household or vocabulary logic: facts come from Home Assistant or deployment config (`scripts/env.sh`).
* Commit only when the owner asks, in small commits with proper messages (the owner has since asked for pushes explicitly, 2026-11-19). Keep Telegram replies short.
* Phase 2 (remote-model escalation and learning) is parked by the owner.
* Telegram messages from the owner (from_id in `tests/local_names.json`) arrive as Monitor events; treat them as the owner's words.

#### 5. Decisions the owner deferred ("let's do these later")
* **A.** The 👎 "Incorrect" button sends the chat to OpenRouter/DeepSeek, which runs with every permission pre-allowed (Gmail send included). Disable? (`runDeepSeekTakeover` in `bridge/bridge.mjs`; the owner-only doors are already stripped from its config.)
* **B.** General mode offers web fetch/search together with machine reads: a malicious page could make RoyVa read a file and leak it in a URL. Options: drop web fetch from general mode, or require approval for it.
* **C.** A general-mode request carried ~100k prompt tokens (mostly cached). Trim to read tools + approval tools?
* Should household members get `ha_read`/`ha_write` (not the machine tools)? One scope change.
* Locks/garage on the no-approval path (owner never said).

#### 6. Candidate next phases (suggested order)
1. **Live verification and tuning of what was built** (section 3), incl. measuring general-mode cost and quality on the 35B.
2. **Doing things later / proactive**: no scheduler and no unprompted messages today ("remind me at 8", "tell me when the garage has been open 10 minutes"). Biggest functional gap. Needs a scheduler plus a push path (the bridge already has `notify`-style sending).
3. **Calendar and other logged-in services** (`calendar` intent is `planned`, tools unbuilt); Google Calendar via OAuth like the Gmail pipeline.
4. **Automation writing properly**: `ha_automation` intent is `planned`; add a validator so a malformed automation is rejected before it is saved.
5. **Phase 2 learning**: remote-model escalation and an agent that learns skills from traces; first showcase is song/YouTube playback (no music source in HA, no yt-dlp). Reference code: `~/RoyVa-old-baseline-reference` (agent-learning, smart-router, gmail-mcp, ha-legacy). Gap data already logged in traces (`missing`).
6. **Persistent memory** across conversations ("always do X when I say Y"). Sessions are the only memory today.
7. Routing: a fresh held-out eval set (current benchmark is tuned and optimistic); extra title-generation call (B5).
8. Enrollment: second real Telegram account test (`/join` -> `/accept` -> `/connect-gmail`); GitHub Pages OAuth relay (`som4tress/royva-oauth-relay`, owner runs the `gh` commands); map Telegram ids to the other household members.

#### 7. Owner actions waiting
* Pushed: `origin` is `https://github.com/som4tress/RoyVa.git` (PUBLIC; pushed by Claude at the owner's request on 2026-11-19, so never commit machine-specific values: see 0.2). Old repo cleanup and the `RoyVa-Hearth` idea are in A4.
* `scripts/deploy.sh` after any commit that touches bridge, gateway or mcp.
* Optional: a dedicated, restricted ssh key for RoyVa on the remote host (the current key is the owner's own).

#### 8. Known issues and tech debt
* `mcp/ha/ha_history.py` hardcodes three family first names; absolute `~` paths in scripts, units and config.
* `config/opencode.baseline.json`, `config/opencode.fix1.json` look stale.
* `ha.broadcast` is `external`-risk; unread-count answers once capped at a page (fixed for exact counts, recheck).
* Env-allowlist ids in `TELEGRAM_ALLOWED_USER_IDS` cannot be revoked from chat (shrink it to the owner).
* The loop guard could stop a legitimate triple re-read of identical state.
* Sessions keep their original tool descriptions; a changed tool schema only reaches NEW conversations (a reply into an old thread keeps the old behavior).
* Existing sessions from before a deploy carry old grants until the gateway re-patches them on the next turn.

#### 9. Where things are
* `gateway/royva_gateway/`: `service.py` (route/prepare/commit), `router.py`, `profiles.py` (grants, prompt text), `general.py`, `scope.py`, `home_context.py` (HA registries, id->name), `registry.py`/`models.py` (data contracts), `sessions.py`, `app.py` (endpoints).
* `gateway/registry/`: `tools.json` (catalog: risk, scope, approval, door) and `intents/*.json`. A fix is usually data or a generic rule, not a code branch.
* `bridge/`: `bridge.mjs` (Telegram + run loop), `permissions.mjs` (approval text, names, takeover strip), `guard.mjs`, `opencode.mjs`, `usage.mjs`, `enroll.mjs`.
* `mcp/ha/`, `mcp/machine/`, `mcp/mail/`: tool servers (stdio JSON-RPC, stdlib only).
* `scripts/`: `deploy.sh`, `check.sh`, `royva-status.sh`, `notify.sh`, `claude-inbox-watch.sh`, `env.sh`, `run-*.sh`. `systemd/`: unit files.
* `runtime/` (git-ignored): `gateway/` (users, sessions, traces, machine.log, gmail), `state/` (telegram.json, usage_totals.json), `data/opencode/opencode.db` (session history; read with python `sqlite3` in read-only mode, tables `session_message`, `session_v2`).
* Debug a conversation: `journalctl --user -u royva-bridge -n 50`, `runtime/gateway/traces.jsonl`, and the OpenCode DB (tool calls are in `session_message.data` -> `content[]` with `state.input/status/error`).
* Env (`scripts/env.sh`): `ROYVA_PROTECTED_DEVICES`, `ROYVA_REMOTE_HOSTS`, `ROYVA_DEFAULT_PERSON`; volume cap `ROYVA_PLAY_VOLUME` (28%) / `ROYVA_MAX_VOLUME` (30%); rehearsal mode: create `runtime/gateway/dry_run` (the write tools report instead of acting).

#### 10. Lessons from this session
* `node --check` and unit tests do not catch a missing import. Run `scripts/check.sh`, deploy with `scripts/deploy.sh`.
* A tool result cut off at a size cap looks like "not found" to the model. Narrow on the server (filters, limits) and say when something was cut.
* A prompt instruction is not enforcement. Where it matters (approvals, secrets, scopes) enforce in code; say so when something is only a prompt rule.
* If you ask the model to "ask first", it may ask in chat text and never call the tool whose own prompt carries the buttons. Tell it to call the gated tool directly.
* Ids that reference each other (device <-> area <-> entity) must be named from their own registry, live, never from the nearest name in earlier output.

#### 11. Regression suite and open audit findings (2026-11-10)
Run before/after every change, no Telegram: `. scripts/env.sh; node tests/regress.mjs` (route + permission checks, ~1 min) and `node tests/regress.mjs --live` (also runs the `live` cases through OpenCode; every permission request is denied, so nothing in the house changes; ~10 min). Cases are in `tests/regress_cases.json`, built from real past queries (`past-NN` are frozen current routing; add the owner's new queries there). Known misroute is tagged `xfail`.
Open findings from the 2026-11-10 audit, not fixed (need an owner decision or more work):
- Any enrolled member can press 👎 (DeepSeek takeover, all servers allowed); gmail servers are not stripped from the takeover config.
- One batch approval keys on action only, so later `tidy_*` calls with a different query/ids ride on it.
- `AskRequest.text` max 8000 chars: long expanded prompts get 422, shown as "routing unreachable".
- Session permissions are only refreshed when grants change, not when mail accounts/readonly change.
- Protected-device check in `ha_write` matches names, writes carry ids (approval still shows live names).
- Steer after Stop is acknowledged then dropped; Deny can send two messages; pending permission left if `onPermission` throws.
- `expected_mcp` omits `machine` and `ha-api`.
- Loop guard trips on read, change, re-read of the same query.

#### 12. Image skill (Qwen-Image-2.1 Q8, stable-diffusion.cpp Vulkan)
* Files: runtime binary `~/llm-server/sdcpp/master-1086` (sd-cli), models in `~/llm-server/models/image/qwen-image-2.1` (denoiser Q8, Qwen3-VL-8B Q8 encoder, VAE, mmproj for editing). Smoke test: `~/llm-server/sdcpp/test-image.sh`.
* MCP server `image-gen` (`mcp/image/image_gen.py`): `generate_image`, `edit_image` (reads photos only from `runtime/data/inbox`, writes to `runtime/data/images`, one render at a time, 900 s timeout). Intent `image_generate` (also web.search/fetch for news memes). Bridge: `images.mjs` sends the picture, `media.mjs` saves incoming photos and adds a `[Attached photo: path]` line.
* Needs `scripts/deploy.sh` (OpenCode restart loads the MCP server). Text-to-image smoke-tested by hand; photo restyle and the live tool path are NOT yet verified end to end. Regression: route cases `image-*`, live case `image-live-draw`.

#### 13. Latest handoff
See A5 (image skill as shipped, open owner decisions, the autonomous scheduled-agents design) and Part B (img_video agent).



*(Archive A2 to A5, B0-old, B1, B2 and the dated entries of 2026-11-23 to 11-27 are in `docs/handoff-archive.md`.)*

## Part B. img_video agent (pictures and narrated video, Qwen-Image 2.1 + Wan 2.2 on the shared 3090 box)

### B0. Current state (2026-11-28) — READ THIS FIRST, everything below B0 is older

**Status.** Committed 2026-11-29. No deploy is needed: agent changes are live on the next request (the MCP spawns a fresh agent per call); `deploy.sh` is only for gateway, bridge or MCP changes. `scripts/check.sh` is green end to end — 470 agent tests, 36 wrapper, and the gateway/bridge suites.

**The path.** request → script → **assets made once** → one keyframe per shot composed from those assets → clips → narration / music / assembly. Everything from clips onward is unchanged. Videos only, switched by `[director] assets`; off restores the old long-per-shot-prompt path.

---

#### B0.1 The asset contract

Everything else serves this one idea: **identity lives in a PICTURE, never in words.** An asset is the picture every shot of that subject copies, so it must be:

| | | enforced by |
|---|---|---|
| **one subject** | or one group that no rectangle can part, shared by its members | `separate()` + `overlap_groups()`; `check_asset(expect=)` |
| **whole** | nothing cut off by the asset's own frame | edge test, `EDGE_MAX` 0.20 |
| **plain background** | nothing of the original room or scene | rembg (photo) / `sat`+`detail` measurement (drawn) |
| **tight** | the subject fills it, so both paths hand over the same scale | `crop()` to the box + 6% pad |
| **pixel-exact, if photographed** | never redrawn, not once | no generative step on the subject |

A subject is **anything** — a person, a dog, a car, a soap bottle. No prompt or check may name a body part.

#### B0.2 How an asset is made

**Photographed subject.** The local vision model boxes every subject (`BOXES_ASK`, 0–1000). `separate()` parts overlapping boxes, but **refuses a one-sided cut that would take more than `MAX_CUT` (0.35) of the wider box** — that is an amputation, not a separation. Whatever still overlaps is grouped by `overlap_groups()`, cropped ONCE to its `union()` box, and **shared**: a sharing character gets no picture of its own and is never drawn from words, and in the keyframe the group takes one slot named for everyone in it (`Picture 2 is Me and Wife`). The crop is then MATTED — rembg u2net, CPU, out of process (`[matte] python`, `runtime/matte`, `img_video/matte_worker.py`) — and stood on flat grey `0xBEBEBE`. Its pixels are never redrawn.

**Drawn subject** (no photo). Drawn once, alone, at `[edit] asset_width x asset_height` = 480×854, with `CHAR_PROMPT`, which asks both that the subject be alone on plain light grey *and* that the entire subject sit inside the frame with empty background above and below. It is then **measured, never matted** (`filmset.inspect` → `matte_worker.py --inspect`, no rembg, 0.03 s): frame saturation, frame flatness, a subject mask taken as "not the background", and that mask's bounding box. If the background is not the plain grey asked for (`sat` > `SAT_MAX` 14, or `detail` > `DETAIL_MAX` 1.5) it raises `ASSET_BG` and is **redrawn** — up to `[edit] asset_candidates` tries. If it is clean it is **cropped to its subject** with the same 6% pad the photo path uses. The cut-off and background tests run BEFORE that crop, because afterwards the subject is meant to reach the edges.

**Place.** Drawn once, empty of every subject — the "plate". Cropped per framing (`PLATE_KEEP`) so a close shot does not show the whole place.

**Addition.** Anything the REQUEST adds to a photographed subject ("wearing gloves") is applied ONCE to the asset by a single Qwen-Image-Edit pass on the already-matted picture, so a bad edit cannot cost the face. Only what the USER wrote reaches it (`said_by_user`), never the writer's own description.

#### B0.3 Keyframes and the checks

Composed by Qwen-Image-Edit 2511 (int8) through `TextEncodeQwenImageEditPlus`, which labels references "Picture 1/2/3" — the only open model with addressable binding. Picture 1 = the plate, Pictures 2–3 = the subjects. Drawn at ~1328×744 (native) and downscaled for the clip: fine detail survives and it costs nothing. `[edit] candidates` (5) per shot; the first clean one wins.

Each candidate is checked by stacking the shot's assets ABOVE the frame in one image (`check_sheet`) and asking the local vision model (`CHECK_ASK`):

- `same` — is each subject the same thing as its reference
- `strangers` — subjects present that are not a reference
- `twinned` — **the same subject appearing more than once** (`strangers` cannot see this: a second Harry Potter *is* a reference)
- `figures` — how many separate subjects, asked but never failed on (it would false-fire on a crowd the script wanted)
- `place_ok`, `cut_off` (top edge of the frame only)

`same`, `strangers` and `twinned` are `IDENTITY` problems and `cost()` weighs them above any framing nit. If every candidate has an identity problem the shot is retried simplified to the first group with a plain action; if that fails too, the best is published and marked `published_with_problems` in `verify.json`.

#### B0.4 Rules proven the hard way — do not undo

1. **CROP a photographed subject, never redraw it.** A redraw invented a different person — measured twice.
2. **Apply additions once, to the ASSET.**
3. **NAME a reference slot; a subject's slot also says WHAT it is** ("Leo, chocolate labrador") or the model keeps the colour and invents the breed. Only the PLACE is left undescribed — describing it overrode its plate.
4. **Draw keyframes at the edit model's native ~1 MP (1328x744).** Not for detail — for INSTRUCTION FOLLOWING. Measured 2026-11-28 on job `20261128-165907` shot 4, same prompt, same slots, same seed, only the size changed: at 1328x744 the couple is composed into the London plate; at 1152x648, 1024x576 and 832x480 the model **ignored the plate and kept the subjects' own photo background** (the night balcony from `ref1.jpg`) — 3 of 3 smaller sizes. Off-native, instruction-following degrades before detail does. It is also very nearly free in time, so there is nothing to trade: measured properly (unique prompt per render so nothing is served from ComfyUI's cache, warm-up discarded, 3 rounds) **1328x744 = 23.7 s, 1152x648 = 23.0 s, 896x504 = 22.2 s** — halving the pixels saves 1.5 s. Do NOT spend effort making the model faithful at a smaller size: at 0.75 MP it would buy 0.7 s a keyframe, about 5 s a video. The cost lives in the reference encode (~5.1 s per connected picture) and fixed overhead, not in the latent.
  - A WRONG number was published here first and is worth remembering: an earlier probe reported 30.0 s at native against 13.6 s at 1152, a "55% saving" and a "cliff above 0.75 MP". Both were artifacts — that probe rendered every size from ONE prompt and ONE set of slots, so only the first (native) paid the real cost and the rest were ComfyUI cache hits, and the first also carried the model load. Any timing probe here must use a unique prompt per render and discard the warm-up.
5. **A posed keyframe is fine** — Wan supplies the motion.
6. **EVERYTHING IS A SUBJECT.** No prompt may say "person", "face", "hair", "clothing", "head" of a subject in general.
7. **A formatting limit must never fail a job — cut instead.** Two whole videos died this way.
8. **Chaining is dead.** A measured 10-link test showed detail at ~61% by clip 4.
9. **Never rate a model's output when you can decide whether to run it at all.** See `MATTE_KEEP` below.
10. **Look at the artifact before saying anything about it.** Every wrong conclusion in this section was a log line or a number believed instead of a picture opened.
11. **Speech and music are separate decisions, and the planner must be told so** — *the clause helps and is NOT a fix; see the retraction below.* A news request ending *"factual reporting, no music"* is planned `narrated: false` some of the time — the whole video then comes out with NO AUDIO STREAM — while the same request without those two words is not. The planner reads "no music" as "no sound". `NARRATED_FIELD` in `pipeline.py` now says otherwise outright. Whenever a planner field is widened, check the shapes it was NOT meant to change (a stroll and a Leo request stayed `narrated: false` 4 of 4 each).
    - **RETRACTED 2026-11-29: "0 of 8 after" did not mean fixed.** Over REAL runs of that request since the clause went in, **1 of 5 still plans silent** (`20261129-053817`). The 0-of-8 was a planner-only probe, and 0 failures in 8 draws happens 17% of the time at a 20% rate — the sample could never have detected the bug's own rate. **An intermittent fault cannot be declared fixed by a sample that would usually show zero failures anyway.** Same error as the retracted "34/35 keyframes clean". Before claiming any intermittent bug is fixed, work out how many runs it takes to tell the new rate from the old one, and say the rate, not "fixed".

#### B0.5 Beliefs that were DISPROVED — do not re-apply

- ~~"A crop box clips the subject's head; pad generously vertically."~~ **Wrong axis and the fix would have made it worse.** The clipping was HORIZONTAL: `separate()` cut the wider box back to its neighbour's edge, taking 45% of it and the owner's head with it (he leans toward her). Measured on job `20261128-124246`: right edge 51.5% subject, top and bottom 0.0%. "Keep horizontal separation strict" *was* the bug.
- ~~"34/35 keyframes clean across five runs."~~ **Not a quality number.** "Clean" never included "each subject appears exactly once", and a scan of 160 keyframes found 8 (5%) holding a duplicate that nothing ever reported.
- ~~"Nothing to matte: a drawn asset is already alone on grey."~~ Over-corrected into ~~"matte a drawn asset like a photo"~~, which is **also wrong**. 27 of 29 drawn backgrounds are already plain, so rembg has nothing to remove and only subtracts: it deleted a bare tree's every branch, welded a hard halo onto smoke / a wire chair / a white cat, and bit a chunk out of a chrome sphere whose reflection matched the backdrop.
- ~~`MATTE_KEEP` — "rate rembg's output by how much of the drawn picture it kept."~~ Implemented, then removed as useless: the SAME tree scored 0.10 on one seed and 2.52 on another, and every subject the owner spotted by eye passed it comfortably.
- ~~"Port `verify.check_picture`'s per-name count to catch duplicates."~~ Measured on the very frame holding two Harry Potters, it answered `Harry Potter: 1`, and on a clean frame `Leo: 2, Harry: 0`. Per-name attribution does not work; count figures first, then ask whether one is repeated.
- ~~"Pin the slot order to the CAST order so two subjects stop swapping sides."~~ **Measured harmful** on a video whose director was already consistent: it flipped 2 of 4 Leo + Harry shots and turned one into two Harry Potters. The order must come from the pair's OWN first shot together, not from the cast. See B0.6a.
- ~~"Matting a drawn asset is what fixed Harry."~~ It was not. The framing sentence in `CHAR_PROMPT` plus the 854 canvas fixed it (0/3 whole before, 7/7 after, across a person, a car and a dog). Matting was bundled in on an unmeasured convergence argument and later measured harmful.

#### B0.6 BUG BOARD (rewritten 2026-11-30; replaces B0.6a to B0.6j and B0.7a, whose full text is in `docs/handoff-archive.md`)

**FIXED** (date, where, evidence):
| fix | where | evidence |
|---|---|---|
| Two subjects keep their sides (slot order = the pair's first shared shot) | `filmset.py`, 2026-11-29 | replayed over 118 jobs; 22 shots reordered; B0.6a in the archive |
| Dog animated into a human | clip size 704x400, 2026-11-29 | B0.6c; poses of ~22% of shots left alone on purpose |
| A character the shot text names is put in the shot | `director.py` | news clips clean after it |
| Cast over two subjects (bug 1) | writer told `MAX_IN_SHOT`, re-ask up to twice, `STILL names` logged | Leo+Harry 7/7 clean, 330 s (before 3 clean, 602 s) |
| The place the keyframe shows disagrees with its plate | place NAME + plate description to the writer, `place_clash` + one re-ask; the keyframe place verdict is advisory only | same run |
| Action cut mid-sentence (150 chars, a 500-era limit) | `ACTION_CHARS` 500 cut at a sentence end (`cut_sentence`); look 200, appearance 480, plate 900 | audit table in the archive (B0.6i) |
| Aspect regression (videos came out 1:1) | `mcp/img_video/server.py`: video tool defaults 16:9, picture set 1:1 | `cf02fbd` had edited the wrong tool |
| Prompt cap 5000 (notes said 500) | agent + box guard | `scripts/remote/prompt-guard-verify.sh` after every ComfyUI restart |
| Edit graph trimmed at cfg 1 | `comfy.edit_workflow` | pixel-identical, 2.7 s (8.8%) faster per fresh keyframe |
| A fixed set changes framing between shots | `filmset.lock_framing`, 2026-11-30 | both news videos: one framing in all 7 shots |
| Narration silent 40-45%, last line clipped | `video.flow_starts`, 2026-11-30 | one-minute tale 45% -> 26% silent |
| Repeated narration lines | `ledger_text` + `narration_novelty` + `min_narration_share`, 2026-11-30 | text test: pairs 12 -> 3 (not yet checked on a full video) |
| A long motion line failed a whole video | cut at a sentence end, 500 chars | job `20261130-064829` |
| A 60 s video re-encoded badly to fit 48 MB | two-pass slow in `video.fit_size` | +0.3 dB; the 50 MB cap itself is real (413 on 64.7 MB) |

**OPEN, in the owner's order of interest:**
1. **Broken keyframes that the checker passes** (entangled subjects; a human-legged dog in keyframe 7) and retries that only change the seed. Owner: retries must change the prompt; describe failures generically, never name body parts (B0.1). Checker ground truth (the owner labels ~24 frames) proposed, not done. The 1-minute run had 3 of 13 keyframes published with problems.
2. **Fail-fast** on a failed keyframe: unbuilt; if built, stop only when every attempt has failed.
3. **Narration end to end:** the ledger and fuller lines were tested on text only; listen to one full video. Real silence is still 26% on a 60 s video (short lines, gaps up to 2.1 s).
4. **Drawn assets cut off at the edge** (bug 2, in nearly every job); the kept draw is chosen by problem count, not severity.
5. **Research can invent the subject** ("the Jensen saga" became a folk singer); the pipeline does not stop when research says "no such thing".
6. **Planner:** a narrated request plans silent about 1 in 5 (B0.4 rule 11); a formatting failure can crash a job; the router sent a video request without the word "video" to the picture-set tool.
7. **Between clips:** camera movement between clips and the news background ("a big screen with changing content", ambient motion) are not built; plate variants for a changing background are parked.
8. **Long videos:** the planner picks a different tale for "any one tale" each run; `MAX_QUERY` 1000 in the wrapper, `stated` 90 and caption 160 are 500-era limits not changed; 13-keyframe jobs spend 745 s in pictures.
9. **Larger files:** only if the owner wants more than 50 MB: a local Bot API server or two-part sending.
10. **Place redrawn under the subjects** (B0.6b, one observation, probe first) and a subject's description printed twice (B0.7a): not re-checked since the place fix.

**Three fixes DIED under test on 2026-11-29 and must not be revived:** slot order by cast order (broke Leo); "no extra subject" in Wan's negative prompt (frame for frame identical); tightening `ACTION_RULE` against poses (rate unchanged, 21.7% vs 28.6%). **Rejected 2026-11-29:** a multi-picture ComfyUI node (+8 s per extra subject; removed from repo and box: no residual nodes), CPU text encoder (97 s, ate the box's CPU), encode-all-then-sample-all (39 s/shot vs 27.5 s).

**The stage tools** (in `agents/img_video/tests/`): `stagerun.sh` (`STOP=direct|images`, `N=`, `SHAPES=`), `stagecheck.py` (10 assertions), `dumpprompts.py`, `resprobe.py`; `bench/edit_fast_probe.py`. `--stop-after direct` is ~2 min and uses the LOCAL llm only; images ~7 min on the box. A full video is 12-29 min. Do not run 12 videos to test a director change.

#### B0.7 Latent bugs found by audit, not yet observed to fire

Read line by line on 2026-11-28: `filmset.py` (all), `matte_worker.py`, `director.py` 317–375 / 742 / 819, `pipeline.py` stage order, `cli.py`, `jobs.reference_paths`. (`verify.py` is the OLD path's checker and is not used here at all.)

- **A4** `_crops` never checks that the box count matches the character count. A surplus character silently gets the WHOLE photo, is not in `cropped`, so it is never matted and falls through to the generative redraw this phase exists to prevent.
- **A12** The box NAMES the vision model returns are thrown away — binding is purely positional, so ONE extra box (a passer-by, a statue, a reflection) shifts every character onto its neighbour's crop. The model is already being asked for the information that would prevent it.
- **A13** A photo that cannot be described becomes one subject (`director.py:355`), so a two-person photo yields a one-character story using the whole photo — the redraw path again.
- **A5 — NO LONGER LATENT, IT FIRED 2026-11-29. See B0.6d.** `ids[:MAX_IN_SHOT]` silently drops the third and later subject of a shot, unlogged.
- **A6** The simplified retry publishes a one-subject frame for a multi-subject shot.
- **A7** `cut_off` watches only the TOP edge of the FRAME; side and bottom are invisible.
- **A8** Both checkers return `[]` (= clean) on any exception, so a dead vision model is indistinguishable from "7/7 clean".
- **A10** `_rank` ties fall back to the description list order, which its own docstring calls unreliable.
- **A11** `assets()` takes `min(...)` of a character's subject indices for a photo.

#### B0.8 Evidence — check any claim above yourself

| what | where |
|---|---|
| the headless asset and the false "7/7 clean" | job `20261128-124246` |
| the merge fix working on the same photo | job `20261128-141956` |
| two Harry Potters published as clean | job `20261128-144809`, shot 1 |
| the suite on everything (Leo 7/7, 5/7; London 7/7, 7/7; 0 duplicates in 28) | jobs `20261128-164032`, `-164736`, `-165907`, `-170511` |
| per-asset `edges`, `problems`, `twinned` | each job's `verify.json` |
| what the checker was actually shown | each job's `assets/checkNN_*.png` |
| the six 640x368 runs the timing table is from | jobs `20261128-194127`, `-195232` (stroll), `-200516`, `-201911`, `-212641` (Leo + Harry), `-211438` (news) |
| the silent news video, and the fix holding | job `20261128-203137` (no audio stream) vs `20261128-204859` and `-211438` (audio, two narrators, speakers alternating male/female) |

**Wan steps stay at 4 (owner, 2026-11-28: "not worth it").** Measured on 2 clips of job `20261128-185716`, same keyframes and seeds, only the step count changed: 4 steps **75.4 s/clip** (job A 71.5 s, job B 79.2 s), 3 steps **64.7 s/clip** (job A 49.5 s, job B 79.9 s). ~66 s off a 30 s video, about 6% - and the LoRA is distilled FOR 4 steps, so the 3-step run is off-spec. Unexplained and worth knowing: only the HIGH-noise pass got faster; the low-noise pass did not move at all. If job B could be made to honour the step count too the saving would roughly double, so that is the thing to look at, not the step count itself. (An earlier estimate of 107 s from the per-step profile was too high - the third estimate today that measurement cut down.)

**Clip size: 640x368 was MEASURED HARMFUL and is being reverted — see B0.6c.** It was chosen on 2026-11-28 ("640 looks reasonably ok") after the owner watched clips of two PEOPLE strolling, and it holds up for that. It does not hold a dog: at 640x368 a subject already posed off its own stance is animated into a human. The speed it bought was **52.4 s per clip against 74.5 s** (-30%), and both Wan passes scale with pixels, unlike the step count.

**End-to-end, as shipped at 640x368 (six full 30 s videos, 2026-11-28 evening).** Each is seven shots.

| stage | time | note |
|---|---|---|
| research + director | 119–168 s | CPU/LLM; overlapped with the pictures |
| pictures (7 keyframes) | 229–353 s | the variance is retried candidates, not size |
| clips (7) | **273–277 s** | was 472–475 s at 832x480 |
| voice (narrated videos only) | ~71 s | overlapped with the clips |
| assembly | ~34 s | was ~56 s |
| **whole video** | **~12 min** | was 15–17.5 min |

A 30 s video is about 12 minutes; a 60 s video about 22–25. The owner has been told this and called it slow — see the hardware note in B0.6/open items. All six runs were 7/7 clean except one at 6 clean + 1 simplified.

**Measured constants, and what breaks if you change them:** `MAX_CUT` 0.35 (above it a cut amputates), `EDGE_MAX` 0.20 (subject lying along an edge = the rectangle cut it), `SAT_MAX` 14 / `DETAIL_MAX` 1.5 (drawn background is not the plain grey asked for; a smooth studio gradient must still pass), `MIN_ALPHA` 0.01 (rembg found nothing), `asset_height` 854 (640 gave a portrait cropped at the thigh, 3 of 3).

**Deleted on 2026-11-27 — do not look for them:** the `take` engine, `takes.py`, `wan_svi.py`, all clip chaining, `verify.check` / `fix_prompt` / `check_size`, the `[verify]` config. One director path only.

#### B0.9 MEASURED AND SETTLED — do not test these again

Every line here was measured on this box on 2026-11-28 with the current code. Re-running any of them is wasted 3090 time.

| Idea | Verdict | The number |
|---|---|---|
| Draw keyframes smaller than native 1 MP | **dead, twice over** | Time: 1328x744 **23.7 s**, 1152x648 **23.0 s**, 896x504 **22.2 s** — halving the pixels saves 1.5 s. Quality: below native the model IGNORES the plate and keeps the subject's own photo background (3 of 3 smaller sizes). |
| `QwenImage21Cache` (KV cache device/quantisation) | **no effect** | auto/int8 **12.2 s** vs none **12.5 s** over 3 rounds. The node's "speeds up when memory starved" does not apply here. |
| Wan 3 steps instead of 4 | **rejected by owner** | 64.7 s vs 75.4 s per clip = ~66 s on a 30 s video (6%), and the LoRA is distilled FOR 4 steps. See the note above. |
| Parallelise the picture and clip stages | **impossible, and would be worse** | One GPU. Interleaving would swap ~14 GB of weights per shot; the current batching exists to load each model once. The CPU work (director, voice, song, assembly) is ALREADY overlapped with the GPU. |
| Rate rembg's output to decide if it ruined a drawn asset (`MATTE_KEEP`) | **built, then deleted** | The SAME tree scored 0.10 on one seed and 2.52 on another. Rating the output cannot work; deciding whether rembg runs at all does. |
| Matte a drawn asset at all | **dead** | 27 of 29 drawn backgrounds are already plain. rembg deleted a tree's branches, haloed smoke/wire/fur, and bit a chunk out of a chrome sphere. |
| Port `verify.check_picture`'s per-name counts to catch duplicates | **dead** | Asked of the frame holding two Harry Potters it answered `Harry Potter: 1`; on a clean frame `Leo: 2, Harry: 0`. Count figures first, then ask whether one is repeated. |
| Clip resolution below 832x480 | **704x400 — 640x368 breaks non-human subjects** | 640 turns a reared dog into a child in a robe (2 of 3 shots); 704, 768 and 832 do not. 704x400 costs 51.5 s per clip against 832x480's 69.6 s, warm to warm. See B0.6c. |
| Kernel-level / custom CUDA work | **wrong target** | Sampling is 71% of the clip stage and is ALREADY INT8 weights + INT8 CK attention + Triton + 4-step distilled LoRAs. The other ~29% is plumbing (model loads, reference encode, VAE decode, mux) and is where software can still act. |

Earlier, from B2 (Wan tuning, still valid): Sage 2 (**CK attention beat it ~7%**), `--fast autotune` (287.3 vs 289.4 s), torch.compile (CK attention's `__dlpack__` breaks dynamo), pinned memory, VAE dtype.

**Still untested and worth doing:** `--fast fp16_accumulation` (needs an owner restart; applies to Wan too, so both must be re-measured), a lighter VAE decoder (**VAEDecode is 55.4 s**, 12% of the clip stage), **why the low-noise Wan pass ignores the step count** (79.2 s at 4 steps, 79.9 s at 3), and the one below.

**DONE AND MEASURED 2026-11-29 (uncommitted): the second text encoder is dropped at cfg 1.0 (`comfy.edit_workflow`); the graph is node-for-node Codex's `fast-api.json` (only the SaveImage prefix differs). Pixel-identical (PSNR inf, twice). Real saving per keyframe: original 30.6 s vs trimmed 27.9 s = 2.7 s, 8.8% (3 renders each, a FRESH plate every render so neither encoder is cached, warm-up discarded, order alternated; `bench/edit_fast_probe.py`). NOT the 13 s / 49% of the Codex handoff (QWEN_IMAGE_EDIT_HANDOFF_2026-11-29.txt, which compared two warm runs with the positive encoder cached, so its 13.85 s is a render with no encoding at all). WHY 2.7 s and not 13 s is not established. An earlier probe of mine reported 1.3 s because it reused the same pictures every round and ComfyUI served the empty-prompt encoder from cache: that number is wrong.**
(Original parked note follows.) **PARKED, reviewed and not yet measured (owner, 2026-11-29: "just make a note we can come to it later"): drop the keyframe graph's second text encoder.**
`comfy.edit_workflow` builds TWO `TextEncodeQwenImageEditPlus` nodes — a positive one and a negative one with an empty prompt — and connects EVERY reference picture to both (`comfy.py:123` and the loop at 132). `[edit] cfg` is **1.0**, and ComfyUI skips the uncond pass entirely at cfg 1, so the negative side is encoded and then thrown away. The existing docstring already said "at cfg 1 it is not sampled, but the node pair is what the model's own template uses" — so this was known and its COST was never measured.
- **How:** point the sampler's `negative` at a `ConditioningZeroOut` fed from the positive node. Our own FLUX text-to-image graph already does exactly this (`comfy.py:166`), so the pattern is in-house.
- **NOT by wiring `negative` to the positive node itself.** It is cheaper and it works today, but positive == negative makes `cond - uncond` identically zero, so if anyone ever raises `[edit] cfg` above 1.0 guidance silently becomes a no-op with no error. `ConditioningZeroOut` keeps behaving correctly.
- **Do not guess the saving.** The arithmetic does not close: the reference encode is ~5.1 s per connected picture (B0.4) and a keyframe connects three, so two encoders would be 30.6 s against a whole keyframe of 23.7 s. Either that 5.1 s already covered both nodes or something dedupes. Measure it: unique prompt per render, warm-up discarded, and **compare the IMAGES, not just the clock** — the whole claim is that the picture is unchanged.

#### B0.10 The 3090 box: where things live, what is tracked, what was cleaned (2026-11-30)

**Disk layout.** Root disk `/` (916 GB): was 671 GB used (78%), now **321 GB (37%)** after the clean-up below. Stripe `/mnt/models` (md127, two SSDs, **RAID 0**, 916 GB): the models (43 files, 289 GB; diffusion 168, text encoders 47, checkpoints 39, loras 8, vae 5) mounted read-only at `/data/models` in the container. ComfyUI runs as container `comfyui-limited` (image `comfyui-local:v0.42.1-cu130`, ComfyUI 0.42.1, torch 2.10.0+cu130, triton 3.6.0, sageattention 1.0.6) with `~/comfyui/data` at `/data`. The dev machine (AMD Strix Halo, no CUDA) cannot run ComfyUI: the agent drives the box over HTTP (port 8188), and that is the architecture to keep.

**Cleaned today** (all with dry-run scripts in `scripts/remote/`, owner ran each): old model copies in `~/comfyui/data/models` (247 GB, 38 files, every one matched on the stripe by path and size; deleted BEFORE the backup was verified, owner accepted the risk), pip + uv caches (30 GB), unused Docker images, the huggingface cache (29 GB: only ACE-Step, the song service runs on the dev machine now), generated files older than 3 days (19 GB). A daily 04:15 crontab line deletes generated files older than 7 days (`gen-clean.sh cron`).

**PENDING, in order:** (1) the model backup: a 243 GB zstd tar (`/mnt/models/_backup/models.tar.zst`, 16% smaller than the 289 GB of models) made on the box; the owner moves it on a USB drive (exFAT/ext4/NTFS, not FAT32) and verifies it here with `box-backup-verify.sh <folder>`; until then the models exist ONLY on the RAID 0 stripe. (2) Redirect generated files to the stripe: `comfy-up-stripe.sh` is changed (mount `/mnt/models/comfy-gen` at `/gen`, `--output-directory /gen/output --input-directory /gen/input --temp-directory /gen/temp`) but NOT yet applied: it needs one ComfyUI restart (interrupts the box: ask first), then `prompt-guard-verify.sh`. (3) `box-snapshot.sh` has not yet been run: it fills `box/` and `docs/box-manifest.md`.

**What is tracked, and what is not.** Tracked: all launchers and build scripts (`scripts/remote/`; the build scripts write their own Dockerfiles), our three custom nodes (`comfy-prompt-guard/prompt_length_guard.py`, `comfy-svi/svi_pro_local.py`, `comfy-wan-diag/wan_timing_diag.py`), and the workflows (the ComfyUI graphs are built in code by `comfy.py`; no workflow is saved on the box, `~/comfyui/data/user` holds only caches). The guard and svi node were fingerprint-identical on the box and in the repo (audit 2026-11-30). NOT tracked until `box-snapshot.sh` runs: the base image's recipe (`~/comfyui/Dockerfile`, `start.sh`), `/opt/extra_paths.yaml` inside the image, the crontab, the package versions and image IDs. ComfyUI's own source is inside the image (no git history); `box-snapshot.sh check` is the drift check. Rule: change the box only through a script in this repo, then run the snapshot.

#### B0.8a The suite by SHAPE — the standing answer to "every time I throw a new use case you come back with regressions"

Every regression in this stretch was a shape nothing re-ran, and the two-anchor news bug was a shape that had **never** run. So the suite is a list of shapes, not of requests, and each entry says what it is FOR. The owner added the last three on 2026-11-29. Scripts: `rerun_all.sh` (the first three) and `rerun_new.sh`. Each shape runs TWICE, because the news bug only appeared because the director varied between two runs of the same request.

| shape | request | what only this one tests |
|---|---|---|
| **stroll** | a couple from a photo walking a city, song | photographed subjects; the SHARED crop (`separate()` refuses to part them, so both take one slot); likeness end to end |
| **leo** | a photo dog + a drawn character across several places | a photo asset and a drawn asset in one frame; many plates; the pair order |
| **news** | two drawn anchors, one studio, taking turns | two narrators alternating; `narrated` vs "no music"; the slot order, which decides left/right completely here |
| **dancers** | a couple dancing to a ballad in a ballroom | TWO DRAWN SUBJECTS OF THE SAME KIND, touching, in ONE place — the news desk's geometry without a desk, so the real test of the slot order outside news, and the hardest case for `twinned` |
| **panchatantra** | a narrated story from the Panchatantra | a narrated STORY whose subjects are ANIMALS: the genericity rule on the narrated path, and duplicates among look-alikes |
| **sherlock** | Sherlock Holmes investigating the Jensen saga, narrated | a drawn single subject carrying RESEARCHED material across several places — news has research but one room, Leo has many places but no research; also `about`, each line naming its subject |

What to read afterwards, per run: `N keyframe(s): N clean` (and any `PUBLISHED WITH PROBLEMS`), the `subjects in slot order` lines, `streams: video audio`, and `narrated` / `narrators` from the storyboard. Then OPEN the video — rule 10.

**HOW TO MEASURE ANYTHING HERE, or you will get a wrong answer.** Three of today's numbers were wrong on the first attempt, all for the same two reasons:
1. **Use a unique prompt for every render.** ComfyUI caches by node inputs, so repeating a prompt with the same slots serves a cache hit — that alone invented a fake "55% saving" for smaller keyframes.
2. **Discard the first render.** It carries the model load (~17 s for the edit model, ~40 s for a t2i->edit swap). Comparing a cold render against warm ones invented a fake "cliff above 0.75 MP".
3. **Look at the pictures, not only the clock.** The same probe that showed a 55% time saving also silently lost the plate.

