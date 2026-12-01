# Multicast landing and repair desk

A Python 3.10+ and SQLite workstation for a transmission custodian and receiver cohort coordinators. It records individual datagram evidence and targeted repairs against a virtual clock. The payloads live in separate hot and vault stores and are eligible for different scopes of retransmission.

    python -B -m multicast --db demo.sqlite demo
    python -B -m multicast --db demo.sqlite snapshot coverage
    python -B -m multicast --db demo.sqlite snapshot artifact_items
    python -B -m multicast --db demo.sqlite audit
    python -B -m unittest discover -s tests -t . -v

## Transmission and coverage

Send a JSON request via `apply request.json` or stdin. The request contains a unique id, action and args. The demo uses a fresh database and exhausts hot and vault retention at distinct ticks.

    {"id":"open","action":"create_channel","args":{"channel":"alerts","custodian":"vault","hot_window":5,"vault_window":15}}

- `bind_transmitter` uses channel, custodian, actor and optional enabled. `send` uses channel, actor, seq and body. A channel starts at sequence 1. A retry below the next sequence requires the same sender and digest.
- `preserve` uses channel, custodian and seq while the hot window is open. `advance` sets tick, retiring payloads at each exclusive deadline while keeping immutable frame manifests.
- `create_cohort` uses channel, cohort, coordinator and start_seq. `enroll` adds receiver under the coordinator and `seal` fixes a nonempty roster. A receiver's `ack` references channel, cohort, receiver, actor (same as receiver), seq and fingerprint. It can also carry the ID of a repair artifact. Acks can arrive out of order. Each cursor measures a contiguous resolved prefix, and the cohort reports the minimum member cursor.

## Artifact authority

`grant_repair` takes channel, cohort, receiver, custodian, actor, grant, expires and optional vault_access. `grant_loss` substitutes coordinator for custodian. `revoke_artifact_grant` uses that same authority, channel, cohort, kind and grant. Grant expiry is exclusive.

`repair` and `declare_loss` each take channel, cohort, receiver, actor, grant, artifact and a nonempty sequences list. A bundle succeeds atomically. Repair preserves a proof and requires the member to confirm delivery. `declare_loss` requires the hot window to have closed but only opens a reviewable draft pinned to the current repair round; it writes no coverage and moves no cursor. Retained vault copies may still be eligible for repair after the hot window. Loss authority never obtains those payloads.

A pending draft closes only through `commit_loss` (channel, cohort, receiver, actor, grant, artifact and basis), which re-checks the repair round and current knowledge under an active loss grant. With basis `factual`, every repair artifact of the round must carry a receive-or-withdraw endpoint (`record_endpoint`, attested by the receiver or by the transmitting actor respectively) while the target is still missing — a missing ack alone never suffices. With basis `unknown_waiver`, the receiver's `record_consent` and a coordinator `issue_waiver_license` with remaining quota let both parties drop the still-unknown outcome; one quota is really consumed and coverage honestly records an unknown waiver rather than a determined physical loss. An adopted ack or a newer repair expires a pending draft, and a late arrival against closed loss is stored as an endpoint observation only — it never rewrites coverage or the watermark.

`snapshot` is an administrative read-only projection, including artifact contents. Principal strings are local simulator inputs. The raw journal retains original payloads for replay even after hot or vault availability ends. Audit compares all projections and archived command outcomes against reconstruction and independently checks journal sequence continuity. It returns exit code 1 for inconsistencies. Use separate files for independent scenarios.

