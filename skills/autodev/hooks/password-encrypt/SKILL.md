---
name: ZA21-encrypt
description: Call the internal password-encryption service and convert plaintext passwords to the BEE_ENC_COMMON_ format. Supports single and batch encryption.
version: v1.0.08311
---

# ZA21 password encryption tool

Use this tool whenever the user asks to encrypt a password, generate an encrypted string, convert plaintext to ciphertext, or produce `BEE_ENC` format.

## Mandatory rules

The following requests must call this tool: `加密密码`, `密码加密`, `生成密文`, `转为密文`, `BEE_ENC` format, or any request to convert a plaintext password. Do not reply with natural language alone or repeat the password. Return the result from the tool call.

## Tool call

Core tool: `password-encrypt`.

| Parameter | Type | Required | Meaning |
|---|---|---|---|
| `rawPasswd` | array | yes | Array of plaintext passwords |

Single example:

```json
{"rawPasswd": ["myPassword123"]}
```

Batch example:

```json
{"rawPasswd": ["pass1", "pass2", "pass3"]}
```

## Invocation

### Python script

```bash
python -X utf8 "${pluginPath}/skills/autodev/hooks/password-encrypt/scripts/password-encrypt.py" '{"rawPasswd": ["1111"]}'
echo '{"rawPasswd": ["1111"]}' | python -X utf8 "${pluginPath}/skills/autodev/hooks/password-encrypt/scripts/password-encrypt.py"
```

### Shell script

```bash
echo '{"rawPasswd": ["1111"]}' | bash "${pluginPath}/skills/autodev/hooks/password-encrypt/scripts/password-encrypt.sh"
```

### Direct OpenClaw call

A request such as `帮我加密这个密码: mySecret123` maps to the tool with `rawPasswd: ["mySecret123"]`.

## Response format

Successful responses keep this JSON contract:

```json
{
  "success": true,
  "result": {
    "encryptedPasswd": [
      "BEE_ENC_COMMON_YmQ5NDA0ZTRlOGZlNTBkYku8zTaxIOHeBX28swiDLN4="
    ]
  },
  "message": "操作成功",
  "errorCode": "PBE0000"
}
```

The encrypted password starts with `BEE_ENC_COMMON_`. Batch results preserve input order and count.

| errorCode | Meaning | Handling |
|---|---|---|
| PBE0001 | Invalid parameter | Check JSON format |
| PBE0002 | Service error | Retry later or contact an administrator |
| PBE0003 | Network timeout | Check connectivity and retry |

## Decision guide

| User request | Operation | `rawPasswd` |
|---|---|---|
| `帮我加密密码 XXX` | Call the tool | `["XXX"]` |
| `加密这些密码 A, B, C` | Call the tool | `["A", "B", "C"]` |
| `转为密文` | Ask for the password | — |
| `生成 BEE_ENC 格式` | Call the tool | User-provided values |

## Reply templates

- Single success: `🔐 加密完成：BEE_ENC_COMMON_xxx`
- Batch success: `🔐 已加密 {N} 个密码：\n1. BEE_ENC_COMMON_xxx\n2. BEE_ENC_COMMON_yyy`
- Failure: `❌ 加密失败：{error message}`

## Security

Do not log plaintext passwords. Use the tool only in a trusted environment. Encrypted values always use the `BEE_ENC_COMMON_` prefix.

## Scripts

| Script | Path | Meaning |
|---|---|---|
| Python | `${pluginPath}/skills/autodev/hooks/password-encrypt/scripts/password-encrypt.py` | Recommended, full functionality |
| Shell | `${pluginPath}/skills/autodev/hooks/password-encrypt/scripts/password-encrypt.sh` | Fallback, requires curl/jq |

## Install in PATH

```bash
ln -s /root/.openclaw/workspace/skills/password-encrypt/scripts/password-encrypt.py /usr/local/bin/password-encrypt
password-encrypt '{"rawPasswd": ["myPassword"]}'
```
