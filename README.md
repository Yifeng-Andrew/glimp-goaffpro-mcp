# Glimp GoAffPro MCP v1.2.0 — local edition

## Architecture

Local Codex / Claude Desktop / Claude Code → MCP over stdio → Python → GoAffPro Admin API and asset CDN.

No AWS services, credentials or permissions are used. Optional loopback HTTP and a private OpenAI Secure MCP Tunnel are provided as development options, not as production hosting. The GoAffPro Admin API remains read-only. The local image download tool writes only to the local filesystem.

## Install on Windows (PowerShell)

Run from the extracted project directory:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m glimp_goaffpro.configure
```

Python 3.13 or a later compatible version can also be used. The credential command prompts privately and stores the API key with keyring. Confirm the selected backend is the native Windows Credential Manager, not a plaintext alternative. Never enter a key in chat or commit it to disk.

## Install on macOS / Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pytest -q
.venv/bin/python -m glimp_goaffpro.configure
```

Check Python is 3.12+. Use macOS Keychain or an approved encrypted Linux keyring. On headless systems without a secure keyring, inject `GOAFFPRO_API_KEY` from an approved secret mechanism. Never commit it, put it in config examples or type the literal value in shell command history. Credential storage and actual client startup must be verified on the target machine.

## Local client registration

Use the absolute path to the project's virtual-environment Python interpreter. The server defaults to stdio. The OS keyring is read under the account running the client.

Codex CLI (also used by supported local Codex clients; check `codex mcp add --help`):

```sh
codex mcp add glimp-goaffpro -- /absolute/path/.venv/bin/python -m glimp_goaffpro.server
codex mcp list
```

Windows example (replace the path):

```powershell
codex mcp add glimp-goaffpro -- 'C:\private\glimp-goaffpro-local\.venv\Scripts\python.exe' -m glimp_goaffpro.server
```

Equivalent entry in `~/.codex/config.toml` (do not overwrite existing entries):

```toml
[mcp_servers.glimp-goaffpro]
command = "/absolute/path/.venv/bin/python"
args = ["-m", "glimp_goaffpro.server"]
```

Claude Desktop: merge this entry under the existing `mcpServers` object in the client configuration and restart Claude Desktop. Replace the illustrative path with the actual absolute interpreter path. The file is commonly `~/Library/Application Support/Claude/claude_desktop_config.json` on macOS and `%APPDATA%\Claude\claude_desktop_config.json` on Windows. Check the current client settings if the location differs.

```json
{
  "mcpServers": {
    "glimp-goaffpro": {
      "command": "C:\\private\\glimp-goaffpro-local\\.venv\\Scripts\\python.exe",
      "args": ["-m", "glimp_goaffpro.server"]
    }
  }
}
```

Claude Code: use a local/user-scope MCP entry, e.g. `claude mcp add --transport stdio glimp-goaffpro -- /absolute/path/.venv/bin/python -m glimp_goaffpro.server`; verify options using the installed CLI help. Do not replace existing configuration.

## Tools

| Tool | Purpose |
|---|---|
| list_affiliates | Read paginated affiliates; date/status/group filters |
| list_new_coaches | Read newly registered affiliates |
| list_pending_coaches | Read pending affiliates |
| list_approved_coaches | Read approved affiliates |
| list_updated_coaches | Read recently updated affiliates (live filter still unverified) |
| get_coach_application | Read one applicant's details and mapped fields, including the recorded `approved_at` when available |
| get_coach_assets | Return profile photo and logo metadata/URLs |
| download_coach_assets | Download original images to local private directory |
| list_recently_approved_coaches | Read currently approved affiliates using the actual `approved_at` |
| list_coach_referral_coupons | List one affiliate's assigned referral coupons |
| get_coach_tags | Read one affiliate's tags |

`list_recently_approved_coaches` applies the approval date window to each upstream page. Follow `next_offset` even if a page has zero matches. Records with no approval timestamp are excluded. The three new tools are available in the local profile. Coupon assignment and removal, tag changes, and pending/approved transitions use a mock HTTP transport in tests. Regular Codex sessions expose no mutation tools.

Not all affiliates are coaches; verify eligibility. Default asset root is `~/.glimp-goaffpro/coach-assets`, with an affiliate-ID subdirectory. Override with `GLIMP_ASSET_DIR` only if a private, non-synchronized path is needed. A changed image is not silently overwritten. No direct Google Drive or Webflow upload is performed. Treat returned coach records, URLs, and downloads as personal data.

## Live acceptance checklist

1. Run the installed client and verify all eleven local tools appear. Do not assume SDK installation or discovery from source compilation alone.
2. With the key configured, retrieve one known affiliate by ID, checking `avatar.url`, company logo, status and website consent against Postman. Use minimum necessary data.
3. Query recent and pending applications with a small limit; confirm timestamps, pagination and status filters.
4. With explicit user approval, download both images and check the returned local paths, file types and sizes. Never log the full responses or credentials. Updated-time filter and long-term URL validity are still unverified.
5. Document what actually passed; if a task needs the original images in ChatGPT or a Google Drive folder, develop a separate authorized file transfer workflow.

## Optional private ChatGPT connection (no AWS)

ChatGPT web custom MCP connections cannot directly reach localhost. OpenAI Secure MCP Tunnel supports private custom MCP testing on a developer machine, subject to Platform and ChatGPT workspace permissions. It is not public plugin hosting. See https://developers.openai.com/api/docs/guides/secure-mcp-tunnels and https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt .

Prefer the tunnel's local stdio mode. Use the same absolute Python interpreter/arguments as above, and set `GLIMP_MCP_PROFILE=tunnel` in the trusted local launch environment. This profile exposes seven read-only tools, removes the local download tool, and reduces bulk data disclosure. Detailed mapped application fields remain available, including personal data. If using loopback HTTP for inspection or a tunnel, set `GLIMP_MCP_TRANSPORT=streamable-http`, run `python -m glimp_goaffpro.server`, and use `http://127.0.0.1:8765/mcp`. It is unauthenticated on loopback; never forward it directly to the public internet. Do not expose it on 0.0.0.0. Use the current official tunnel-client onboarding instructions to create/select a private tunnel, provide the restricted tunnel runtime credential securely, test readiness, and connect from ChatGPT Plugins using Tunnel. Keep the host/client running, then stop after testing. No tunnel is provisioned by this package.

## Codex cloud development

Use this repo in a cloud task to edit code and run mocked tests. Real GoAffPro requests require permitted network access and a separately configured secure environment secret. Do not assume an interactive keyring works in a headless sandbox. The task environment is not a durable public hosting service; do not rely on its process or URL surviving task completion. Do not persist real customer images in shared repositories or task outputs.

## Future AWS migration

Keep the earlier AWS Lambda package separate. Reuse the core API and field mapping in the future Lambda adapter, and re-test the remote OAuth and transport configuration on deployment. This local edition intentionally excludes AWS authentication, IAM templates, AWS SDK and infrastructure scripts. No Zoho API or write-capable service is included.
