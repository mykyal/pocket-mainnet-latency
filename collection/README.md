# Collect another warm campaign

**Live use spends money and signs MainNet requests.** Offline reproduction never needs a client, key or cloud account. Only the warm protocol is implemented for new runs.

## Rehearse

From the repository root on Linux amd64 with Python 3.12, run `python3 -IB collection/prepare.py --simulate`. Six simulated sessions exercise scheduling, interrupted calls, spend checks, filtering and cleanup. A simulation cannot qualify a client.

Review the [protocol](METHODS.md), [design](design.json), [controller](warm.py) and [client](client/) before use. The client includes the study’s timing, line protocol and response binding changes. No historical executable is required.

## Build and qualify

Use Linux amd64, Python 3.12 and the exact [Go release](https://go.dev/dl/) in [go.mod](client/go.mod). From the repository root, use a fresh private directory outside Git. The first block downloads the compiler and dependencies. Stop on any error.

```bash
WORK=$(mktemp -d "$HOME/pocket-build.XXXXXXXX") &&
curl -fLSs https://go.dev/dl/go1.27.3.linux-amd64.tar.gz -o "$WORK/go.tar.gz" &&
echo "65efbc80fdc1fa2cd2631cad5b481777a68e8725f34e89f50fc6ac714e379b40  $WORK/go.tar.gz" | sha256sum -c - &&
tar -xzf "$WORK/go.tar.gz" -C "$WORK" &&
export PATH="$WORK/go/bin:$PATH" GOPATH="$WORK/gopath" GOCACHE="$WORK/build-cache" &&
export GOENV=off GOTOOLCHAIN=local GOWORK=off &&
unset GOMODCACHE GOFLAGS &&
go version &&
(cd collection/client && go mod download && go mod verify)
```

The remaining steps use local files and loopback only. Keep this terminal open.

```bash
python3 -IB collection/prepare.py --build "$WORK/operator"
cd "$WORK/operator/collector"
python3 -IB collection/warm.py verify
sha256sum ../pocket-ap
```

[Preparation](prepare.py) checks the manifest, stages a private copy and records compiler, source, flags and binary digests in `collection/build.json`. [Qualification](controller/signed_check.py) rebuilds the binary, checks byte identity and tests signed replies over local TLS in an isolated test build. An inert request and ephemeral keys exercise the response checks. A second exchange must reuse the connection after a 12-second pause.

**December 2026 check.** Two clean Linux amd64 builds with separate build caches each reported `controller passed | signed client passed`. Both produced SHA-256 `dc96cd6ed5072f5e06ad6f371662f125eadcb9dcee281a9367f65a5463c8ed3b`. This is a comparison value. Qualification verifies your build locally and grants no spending approval. It does not establish compatibility with live endpoints.

Keep `$WORK` private. Run subsequent commands from `$WORK/operator/collector`. A failed check blocks launch. Retry an interrupted fixture with `python3 -IB collection/warm.py verify`. Start fresh for changed sources or binaries. Never copy a verification stamp.

## Review before spending

`python3 -IB collection/warm.py review` performs authenticated AWS reads, public Pocket queries, provider initialisation and local planning. It requires a terminal, AWS CLI v2 with the intended default account, pocketd, curl, OpenSSH and the [pinned Terraform executable](controller/protocol.py) on PATH or in `../.tools/terraform`. The configuration requires Terraform 1.17.1 or later in 1.x and AWS provider 6.36.0.

Check the account, application, endpoints, host access, price, allowance and expiry. The plan covers 31 probes, 31 references, 8,928 distributed calls, 12 qualification calls and 28,830 TCP attempts. The logical ceiling cannot cap the invoice. Controller and host limits are 210 and 240 minutes.

## Authorise one run

`python3 -IB collection/warm.py run CAMPAIGN` requires a fresh, unused review ID and explicit interactive approval. Enter alone exits. Use only a disposable application key at the hidden prompt. It reaches probes over authenticated SSH and enters the client process environment. Keep the controller online through teardown. Never resend uncertain calls.

## Recover and export

Use the same review ID with `python3 -IB collection/warm.py COMMAND CAMPAIGN`.

| Command | Purpose |
|---|---|
| `cleanup` | Recover outstanding resources after interruption |
| `audit` | Check saved evidence and cleanup receipts |
| `analyse` | Rebuild or verify the filtered results |

Require empty states, two empty inventories and no unresolved errors before another run. Host expiry alone cannot prove cleanup. Preserve `../private-v2/` and all receipts privately. Inspect `../private-v2/CAMPAIGN/warm-results/Warm_Results.zip` before sharing. Give only that filtered archive to the [offline analysis](../README.md). For incomplete runs use the coverage tables.
