# Configure a new measurement project

For the completed experiment, use the numerical dataset and offline analysis. The code here is an account-configurable derivative of recovery 2.0.1. Configuration was tested offline. A new live deployment needs working pinned tools and separate engineering qualification.

## Offline setup check

From the repository root, this example uses deliberately fictional identities and only writes local files. Choose a new path outside the repository.

```bash
python collection/configure_collection.py \
  --root ../pocket-demo-config --account-id 123456789012 \
  --discovery collection/discovery.example.json \
  --domain a.example --domain b.example --domain c.example
```

## Prepare a real configuration

Provide a compatible, adequately funded, undelegated Pocket MainNet application, an authorised AWS account and a recent discovery snapshot. Discovery uses read-only `pocketd` and `curl`. Set `POCKET_APPLICATION_ADDRESS` and `MEASUREMENT_AWS_ACCOUNT` from your own records before running:

```bash
umask 077
python collection/template/public_tool/discover.py --address "$POCKET_APPLICATION_ADDRESS" \
  --service eth --output ../private-mainnet-discovery.json
python collection/configure_collection.py --root ../pocket-mainnet-local \
  --account-id "$MEASUREMENT_AWS_ACCOUNT" --discovery ../private-mainnet-discovery.json
```

The configurator defaults to the three study domains. To choose a different mixture, pass three distinct eligible `--domain` values. It pins the exact URLs in the discovery snapshot and writes a new schedule, source manifest and plan digest.

## Run the guarded launcher only after qualification

From the generated local project, `python public_tool/launch_mainnet_campaign.py --help` shows the available paths. Add the executables to that project’s `.tools/` and set it on PATH. Prerequisites are Linux and Python, AWS CLI v2 with login/export support, OpenSSH, curl, openssl, pocketd, pinned Terraform 1.17.1 Linux amd64 and the exact guarded relay client. The scripts use the AWS `default` profile and pin AWS provider 6.36.0.

| Required executable | SHA-256 |
|---|---|
| `.tools/pocket-ap-mainnet` | `ad8e37adab636ccd41c205b3b236dc47b87f4cfcb444b4f2e8a6e696d9e2a3e5` |
| `.tools/terraform` | `1eaecd79a92a0114d70017b5d5e274c12e5b4561d971ff0b5e24073cddd287dc` |

The binary bytes are external prerequisites. The captured source delta is in [client/](client/README.md). An independently usable qualified rebuild remains open. Keep execution and source-review identities distinct.

Use `--check` locally to verify prerequisites, then `--validate` for the two-instance engineering run after signing in and reviewing the cloud cost and approval phrase. Production’s default launcher path has its own approval. It asks for the disposable signing key through a hidden prompt, sends it over pinned SSH for local signing, and runs with cloud, time and relay limits. Each approval is campaign-specific. Review the initial quote and final cleanup before drawing conclusions about costs.

For a recovery operation, retain the exact printed campaign ID. Use `--plan-only ID` for unapproved saved-plan work and `--resume ID` for the current verified run. An approved run cannot safely be reissued under a new identifier. For a failed run that has exited and left resources, use the existing `--cleanup ID` command under the correct AWS account and check archived inventories. Use `--export ID` for an existing completed campaign. Keep local plan state, raw results, keys and the discovery snapshot in private storage. A different campaign needs its own analysis adapter and evidence review.
