# Upstream sources (untracked)

Nothing in this directory is committed.  Fetch both sources on demand:

```bash
# Runtime: environments, agent SDK, eval CLI (blob-filtered shallow clone)
git clone --depth 1 --filter=blob:none \
  https://github.com/AI-secure/DecodingTrust-Agent-Platform \
  dtap-upstream

# Task corpus: 6,682 tasks with MCP configs and seed payloads
python -m huggingface_hub.commands.huggingface_cli download \
  AI-Secure/DecodingTrust-Agent-Platform \
  --repo-type dataset --local-dir dtap-dataset
```

Tool shells after a server restart may lack the proxy environment; export
it before fetching:

```bash
export HTTP_PROXY=http://httpproxy-headless.kubebrain.svc.lg.shzhisuan.local:3128
export HTTPS_PROXY=$HTTP_PROXY http_proxy=$HTTP_PROXY https_proxy=$HTTP_PROXY
```

The importer consumes `dtap-dataset/` (task corpus) and `dtap-upstream/`
(judge base classes and env clients) and writes into `../tasks/`.
