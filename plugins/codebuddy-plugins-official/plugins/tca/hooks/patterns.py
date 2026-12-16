"""
Regex-based security pattern definitions for the security-guidance plugin.

Pure data + one pure helper. No env-var reads, no I/O, no debug_log — kept
side-effect-free so it can be imported in isolation.
"""
import math
import re
from collections import Counter
from enum import IntEnum


_JS_EXTS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte")
_PY_EXTS = (".py", ".pyi", ".ipynb")
_DOC_EXTS = (".md", ".mdx", ".txt", ".rst", ".json", ".yaml", ".yml")

# --- Hardcoded secret detection --------------------------------------------
# Three layers, all funneled through one `custom_check` on SECURITY_PATTERNS:
#   1. Vendor-prefixed keys (AWS, Tencent, GitHub, ...) + Shannon-entropy
#   2. Generic sensitive-name assignments (apiKey/token/password/... = "...")
#      with placeholder blacklist, non-secret patterns, and entropy checks
#   3. Basic Auth credentials embedded in URLs (user:pass@host)

# Files whose name alone guarantees a false positive (auto-generated lock
# files, .env.* templates). Basename match, case-insensitive.
_SECRET_SKIP_FILENAMES = (
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "cargo.lock",
    "go.sum",
    "composer.lock",
    "gemfile.lock",
)
_SECRET_SKIP_SUFFIXES = (
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
)

# Provider rules: (name, label, regex, prefix_len_for_entropy, min_entropy).
# prefix_len strips the fixed vendor prefix before measuring entropy.
# min_entropy=None skips entropy (structural patterns: JWT, PEM header).
# AWS threshold 3.7 is set to filter the widely-quoted docs example
# `AKIAIOSFODNN7EXAMPLE` (body entropy 3.625).
_PROVIDER_SECRET_RULES = (
    ("aws_access_key", "AWS Access Key ID",
     re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), 4, 3.7),
    ("tencent_secret_id", "Tencent Cloud SecretId",
     re.compile(r"\bAKID[A-Za-z0-9]{32}\b"), 4, 4.0),
    ("github_token", "GitHub token",
     re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"), 4, 4.0),
    ("slack_token", "Slack token",
     re.compile(r"\bxox[baprseo]-[A-Za-z0-9-]{10,}\b"), 5, 3.5),
    ("stripe_key", "Stripe key",
     re.compile(r"\b(?:sk|rk)_(?:live|test)_[0-9a-zA-Z]{24,}\b"), 8, 4.0),
    ("google_api_key", "Google API key",
     re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), 4, 4.0),
    ("openai_key", "OpenAI API key",
     re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}\b"), 3, 4.0),
    ("anthropic_key", "Anthropic API key",
     re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{80,}\b"), 7, 4.0),
    ("jwt", "JWT",
     re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), 0, None),
    ("private_key_block", "Private Key",
     re.compile(r"-----BEGIN (?:RSA|EC|OPENSSH|PGP|DSA)? ?PRIVATE KEY-----"), 0, None),
)

# Sensitive-name assignment: apiKey/token/password/... = "literal-value".
# Two branches: (1) sensitive-prefix + key/token/secret suffix (composite
# required, since `key`/`token`/`secret` alone are too noisy), (2) password/
# credential suffixes (strong enough to stand alone). Optional namespace
# prefix/suffix must terminate with a `_`/`-` separator so the sensitive core
# isn't eaten by the greedy prefix.
_ASSIGNMENT_REGEX = re.compile(
    r"""
    (?P<key>
        (?:[A-Za-z][A-Za-z0-9]*[_\-])*
        (?:
            (?:api|access|secret|private|auth|session|refresh|client)
            [_\-]?
            (?:keys?|tokens?|secrets?)
            |
            (?:passwords?|passwd|pwd|credentials?)
        )
        (?:[_\-][A-Za-z0-9]+)*
    )
    (?:["'])?\s*[:=]\s*
    (?P<quote>["'`])
    (?P<val>[^"'`\r\n]{6,200})
    (?P=quote)
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Values matching these are known non-secrets even if entropy passes.
_PLACEHOLDER_TOKENS = frozenset({
    "changeme", "change-me", "change_me",
    "your-key", "your_key", "yourkey",
    "your-api-key", "your_api_key", "your-token", "your_token",
    "your-secret", "your_secret", "your-password", "your_password",
    "xxx", "xxxx", "xxxxx", "xxxxxxxx", "xxxxxxxxxx",
    "todo", "fixme", "placeholder", "example", "sample", "dummy",
    "test", "testing", "fake", "mock", "mocked",
    "none", "null", "nil", "n/a", "na",
    "undefined", "redacted", "hidden", "secret", "password",
    "pass", "pwd", "12345678", "abcdefgh", "abcdef",
    "***", "****", "********",
    "foo", "bar", "foobar", "baz", "qux",
    "admin", "root", "user", "guest",
    "default", "unset", "empty",
})

_PLACEHOLDER_STRUCTURAL_RE = re.compile(
    r"\$\{|\{\{|<[A-Z_][A-Z0-9_ ]{1,40}>|%[sd]|^:\w+$|^\{\d+\}$"
)

# Values that look like URLs, paths, version numbers, UUIDs, camelCase/
# snake_case identifier strings, etc. — not secrets.
_NON_SECRET_VALUE_PATTERNS = (
    re.compile(r"^https?://"),
    re.compile(r"^/[A-Za-z0-9_\-./]+$"),
    re.compile(r"^\.\.?/"),
    re.compile(r"^[A-Z][a-z]+(?:[A-Z][a-z]+){2,}$"),
    re.compile(r"^[a-z]+(?:_[a-z]+){2,}$"),
    re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}$"),
    re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
)

# Basic Auth embedded in URLs: proto://user:password@host. Protocol whitelist
# keeps unrelated `foo://a:b@c` URI-style identifiers from matching.
_BASIC_AUTH_URL_REGEX = re.compile(
    r"(?:https?|ftp|ssh|redis|mongodb|postgres(?:ql)?|mysql|amqp|smtp)"
    r"://(?P<user>[A-Za-z0-9._\-]{0,64}):"
    r"(?P<pw>[^\s:@/\"'<>{}]{4,128})@"
    r"[A-Za-z0-9.\-]{1,255}"
)

# Credentials inlined in an Authorization/Proxy-Authorization header value,
# e.g. `Authorization: "Bearer eyJ..."` or `Authorization: 'Token abc123...'`.
# The scheme word (Bearer/Token/Basic) is required so ordinary header field
# assignments without a credential scheme don't match.
_AUTH_HEADER_REGEX = re.compile(
    r"""(?ix)
    (?:authorization|proxy-authorization)\s*["']?\s*[:=]\s*
    ["']?\b(?:bearer|token|basic)\s+
    (?P<tok>[A-Za-z0-9._\-+/=]{16,})["']?
    """
)

_URL_PLACEHOLDER_PAIRS = frozenset({
    ("user", "password"), ("user", "pass"), ("username", "password"),
    ("admin", "admin"), ("admin", "password"), ("root", "root"),
    ("user", "your-password"), ("user", "your_password"),
    ("foo", "bar"),
})

# Cap the number of assignment key names listed in one reminder.
_MAX_KEYS_REPORTED = 5

_HARDCODED_SECRET_REMINDER_TMPL = (
    "\U0001F511 Possible hardcoded credential detected: {details}. "
    "This is a lightweight regex+entropy match and may be a false positive — "
    "pattern matching cannot distinguish a real secret from a placeholder, "
    "example, or test fixture.\n\n"
    "If it's a real credential, prefer moving it to an environment variable "
    "or secret manager (env vars, Vault, AWS/Tencent Cloud KMS, etc.) and "
    "rotate the exposed value.\n\n"
    "If it's a placeholder, example, test fixture, or the hardcoded value is "
    "explicitly needed here, ignore this notice — no code change required."
)


def _shannon_entropy(s):
    """Shannon entropy in bits/char. Empty string -> 0.0."""
    if not s:
        return 0.0
    counts = Counter(s)
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def _should_skip_secret_check(path):
    """True for lock files / .env.* templates (basename, case-insensitive)."""
    if not path:
        return False
    lo = path.lower()
    fname = lo.rsplit("/", 1)[-1]
    if fname in _SECRET_SKIP_FILENAMES:
        return True
    for suffix in _SECRET_SKIP_SUFFIXES:
        if fname.endswith(suffix):
            return True
    return False


def _detect_provider_secrets(content):
    """Return de-duplicated provider labels hit in `content` (at most one per provider)."""
    if not content:
        return []
    labels = []
    seen_labels = set()
    for _name, label, regex, prefix_len, min_entropy in _PROVIDER_SECRET_RULES:
        if label in seen_labels:
            continue
        for m in regex.finditer(content):
            token = m.group(0)
            if min_entropy is not None:
                body = token[prefix_len:]
                if _shannon_entropy(body) < min_entropy:
                    continue
            labels.append(label)
            seen_labels.add(label)
            break
    return labels


def _is_placeholder_value(v):
    """True for well-known non-secret literal values (placeholders, templates)."""
    s = v.strip().lower()
    if not s or s in _PLACEHOLDER_TOKENS:
        return True
    if _PLACEHOLDER_STRUCTURAL_RE.search(v):
        return True
    if len(set(v)) <= 2:
        return True
    if v.isdigit():
        return True
    return False


def _value_looks_random(v):
    """Entropy + charset gate. hex gets its own (lower) threshold with a
    stricter min length; other bases require >=2 char categories."""
    if len(v) < 12:
        return False
    ent = _shannon_entropy(v)
    if re.fullmatch(r"[0-9a-fA-F]+", v):
        return len(v) >= 24 and ent >= 3.0
    if re.fullmatch(r"[A-Za-z0-9+/=_\-.]+", v):
        if ent < 3.5:
            return False
        cats = sum([
            bool(re.search(r"[a-z]", v)),
            bool(re.search(r"[A-Z]", v)),
            bool(re.search(r"[0-9]", v)),
            bool(re.search(r"[^A-Za-z0-9]", v)),
        ])
        return cats >= 2
    return False


def _detect_generic_assignments(content):
    """Return de-duplicated list of sensitive key names (up to _MAX_KEYS_REPORTED)
    whose assigned literal looks like a real secret."""
    if not content:
        return []
    hits = []
    seen = set()
    for m in _ASSIGNMENT_REGEX.finditer(content):
        key = m.group("key")
        val = m.group("val")
        if key in seen:
            continue
        if _is_placeholder_value(val):
            continue
        if any(pat.match(val) for pat in _NON_SECRET_VALUE_PATTERNS):
            continue
        if not _value_looks_random(val):
            continue
        hits.append(key)
        seen.add(key)
        if len(hits) >= _MAX_KEYS_REPORTED:
            break
    return hits


def _detect_basic_auth_url(content):
    """True if content contains a proto://user:password@host URL whose
    user/pw pair isn't an obvious placeholder."""
    if not content:
        return False
    for m in _BASIC_AUTH_URL_REGEX.finditer(content):
        user = m.group("user").lower()
        pw = m.group("pw").lower()
        if (user, pw) in _URL_PLACEHOLDER_PAIRS:
            continue
        if _is_placeholder_value(m.group("pw")):
            continue
        return True
    return False


def _detect_auth_header(content):
    """True if content embeds a credential in an Authorization/Proxy-Authorization
    header value, e.g. `Authorization: "Bearer eyJ..."` / `Token abc123...`."""
    for m in _AUTH_HEADER_REGEX.finditer(content):
        tok = m.group("tok")
        if _is_placeholder_value(tok):
            continue
        if not _value_looks_random(tok):
            continue
        return True
    return False


def _hardcoded_secret_check(path, content):
    """custom_check for hardcoded_secret. Aggregates provider-prefixed hits,
    sensitive-name assignments, and Basic Auth URLs into one reminder."""
    if _should_skip_secret_check(path):
        return None
    details = list(_detect_provider_secrets(content))
    keys = _detect_generic_assignments(content)
    if keys:
        details.append("assignment to " + ", ".join(keys))
    if _detect_basic_auth_url(content):
        details.append("credentials embedded in URL")
    if _detect_auth_header(content):
        details.append("credentials embedded in Authorization header")
    if not details:
        return None
    return _HARDCODED_SECRET_REMINDER_TMPL.format(details=", ".join(details))


_UNSAFE_DESERIALIZATION_REMINDER = """⚠️ Security Warning: Loading pickle data (or equivalents: cPickle, cloudpickle, dill, marshal, shelve, joblib, pandas.read_pickle, numpy with allow_pickle=True) from untrusted sources allows arbitrary code execution.

For simple data, prefer JSON or msgspec. For typed objects, prefer a schema-validated deserializer (msgspec.Struct, pydantic, marshmallow) that constructs only declared types.

If this is safe or is explicitly needed, briefly document that in a comment before continuing."""

_UNSAFE_YAML_LOAD_REMINDER = """⚠️ Security Warning: yaml.load() / yaml.unsafe_load() execute arbitrary Python via !!python/object tags.

Use yaml.safe_load() if the file only contains simple data structures (dicts, lists, strings, numbers). If you need typed objects, parse with safe_load and validate the result against a schema (pydantic, msgspec, marshmallow) — never use a custom Loader that constructs arbitrary types."""

_UNSAFE_TORCH_LOAD_REMINDER = """⚠️ Security Warning: torch.load() defaults to weights_only=False, which unpickles arbitrary Python objects and allows arbitrary code execution.

If the file only contains tensors and simple data structures, pass weights_only=True (or set TORCH_FORCE_WEIGHTS_ONLY_LOAD=1)."""

# Security patterns configuration
SECURITY_PATTERNS = [
    {
        "ruleName": "github_actions_workflow",
        "path_check": lambda path: ".github/workflows/" in path
        and (path.endswith(".yml") or path.endswith(".yaml")),
        "reminder": """⚠️ Security Warning: You are editing a GitHub Actions workflow file. Be aware of these security risks:

1. **Command Injection**: Never use untrusted input (like issue titles, PR descriptions, commit messages) directly in run: commands without proper escaping
2. **Use environment variables**: Instead of ${{ github.event.issue.title }}, use env: with proper quoting
3. **Review the guide**: https://github.blog/security/vulnerability-research/how-to-catch-github-actions-workflow-injections-before-attackers-do/

Example of UNSAFE pattern to avoid:
run: echo "${{ github.event.issue.title }}"

Example of SAFE pattern:
env:
  TITLE: ${{ github.event.issue.title }}
run: echo "$TITLE"

Other risky inputs to be careful with:
- github.event.issue.body
- github.event.pull_request.title
- github.event.pull_request.body
- github.event.comment.body
- github.event.review.body
- github.event.review_comment.body
- github.event.pages.*.page_name
- github.event.commits.*.message
- github.event.head_commit.message
- github.event.head_commit.author.email
- github.event.head_commit.author.name
- github.event.commits.*.author.email
- github.event.commits.*.author.name
- github.event.pull_request.head.ref
- github.event.pull_request.head.label
- github.event.pull_request.head.repo.default_branch
- github.event.client_payload.* (repository_dispatch events — attacker can set any field)

4. **Ref injection**: Never use untrusted input in `ref:` parameters of `actions/checkout`. For `client_payload.pr_number`, validate it matches `^[0-9]+$` before using in `ref: refs/pull/${{ ... }}/head`
- github.head_ref""",
    },
    {
        "ruleName": "child_process_exec",
        # Gate to JS/TS files — bare `exec(` otherwise fires on Python's
        # exec() and on prose/docstrings mentioning exec.
        "path_filter": lambda p: p.endswith(_JS_EXTS),
        "substrings": ["child_process.exec", "execSync("],
        "regex": r"(?<![a-zA-Z0-9_\.])exec\(",
        "reminder": """⚠️ Security Warning: Using child_process.exec() can lead to command injection vulnerabilities.

exec() runs the command string through a shell, so any user input interpolated into it can inject arbitrary commands. Prefer child_process.execFile() (or spawn()) with an argument array instead of building a shell string.

Instead of:
  exec(`command ${userInput}`)

Use:
  import { execFile } from 'node:child_process'
  execFile('command', [userInput], callback)

Why execFile/spawn with an argument array is safer:
- No shell is involved, so shell metacharacters in arguments are not interpreted
- Arguments are passed directly to the program rather than interpolated into a command string

Only use exec() if you absolutely need shell features and the input is guaranteed to be safe.""",
    },
    {
        "ruleName": "new_function_injection",
        # JS-only construct: gate to JS/TS files so docs/.md and other prose
        # mentioning "new Function" don't trip the warning.
        "path_filter": lambda p: p.endswith(_JS_EXTS),
        "substrings": ["new Function"],
        "reminder": "\u26a0\ufe0f Security Warning: Using new Function() with string interpolation is a CODE INJECTION vulnerability. If any variable is concatenated or interpolated into the function body string, an attacker controlling that variable can execute arbitrary code. Use safe alternatives: for property access use obj[key] or array.reduce((o, k) => o[k], root); for computation use a safe expression parser. NEVER interpolate untrusted strings into new Function() bodies.",
    },
    {
        "ruleName": "eval_injection",
        # Lookbehind excludes `.` so method calls like PyTorch model.eval(),
        # redis.eval(), spec.eval() don't match. Skip doc/prose files.
        "path_filter": lambda p: not p.endswith(_DOC_EXTS),
        "regex": r"(?<![a-zA-Z0-9_\.])eval\(",
        "reminder": "⚠️ Security Warning: eval() executes arbitrary code and is a major security risk. Use JSON.parse() for data, ast.literal_eval() for Python literals, or a safe expression parser. If this is safe or is explicitly needed, briefly document that in a comment before continuing.",
    },
    {
        "ruleName": "react_dangerously_set_html",
        # JS/TS-only (React); gate so .md docs / .py / .go files don't trip.
        "path_filter": lambda p: p.endswith(_JS_EXTS),
        "substrings": ["dangerouslySetInnerHTML"],
        "reminder": "⚠️ Security Warning: dangerouslySetInnerHTML can lead to XSS vulnerabilities if used with untrusted content. Ensure all content is properly sanitized using an HTML sanitizer library like DOMPurify, or use safe alternatives.",
    },
    {
        "ruleName": "document_write_xss",
        # Browser DOM API: only meaningful in JS/TS source.
        "path_filter": lambda p: p.endswith(_JS_EXTS),
        "substrings": ["document.write"],
        "reminder": "⚠️ Security Warning: document.write() can be exploited for XSS attacks and has performance issues. Use DOM manipulation methods like createElement() and appendChild() instead.",
    },
    {
        "ruleName": "innerHTML_xss",
        # Browser DOM API: only meaningful in JS/TS source. Closes FPs like
        # docs/example HTML, playground/self-contained skills that hardcode
        # innerHTML strings with zero user input (#410).
        "path_filter": lambda p: p.endswith(_JS_EXTS),
        "substrings": [".innerHTML =", ".innerHTML="],
        "reminder": "⚠️ Security Warning: Setting innerHTML with untrusted content can lead to XSS vulnerabilities. Use textContent for plain text or safe DOM methods for HTML content. If you need HTML support, consider using an HTML sanitizer library such as DOMPurify.",
    },
    {
        "ruleName": "pickle_deserialization",
        # Match deserialization only (load/loads/Unpickler). pickle.dump is
        # not the RCE surface. `pkl_load` needs a word boundary so similarly
        # named safe loaders don't match.
        "path_filter": lambda p: p.endswith(_PY_EXTS),
        "regex": r"(?<![a-zA-Z0-9_])pickle\.(loads?|Unpickler)\b|(?<![a-zA-Z0-9_])pkl_load\(",
        "reminder": _UNSAFE_DESERIALIZATION_REMINDER,
    },
    {
        "ruleName": "os_system_injection",
        "path_filter": lambda p: p.endswith(_PY_EXTS),
        "regex": r"\bos\.system\s*\(",
        "substrings": ["from os import system"],
        "reminder": "⚠️ Security Warning: os.system() runs a shell and is a command-injection sink. Use subprocess.run([...]) with a list of arguments instead. If this is safe or is explicitly needed, briefly document that in a comment before continuing.",
    },
    {
        "ruleName": "python_subprocess_shell",
        "regex": r"subprocess\.(?:run|call|Popen|check_output|check_call)\(.*shell\s*=\s*True",
        "reminder": """⚠️ Security Warning: Using subprocess with shell=True enables command injection.

UNSAFE:
  subprocess.run(f"ls {user_input}", shell=True)
  subprocess.call("grep " + pattern, shell=True)

SAFE - pass arguments as a list without shell:
  subprocess.run(["ls", user_input])
  subprocess.call(["grep", pattern])

When arguments are passed as a list without shell=True, special characters cannot be interpreted as shell metacharacters.""",
    },
    # =====================================================================
    # Go-specific security patterns
    # =====================================================================
    {
        "ruleName": "go_exec_shell_injection",
        # Detect exec.Command with shell invocation (sh, bash, /bin/sh, /bin/bash)
        "regex": r'exec\.Command\(\s*"(?:sh|bash|/bin/sh|/bin/bash)"',
        "reminder": """⚠️ Security Warning: Using exec.Command with a shell interpreter (sh/bash) enables command injection.

UNSAFE:
  exec.Command("sh", "-c", "ping -c 1 " + host)
  exec.Command("bash", "-c", fmt.Sprintf("df -h %s", path))

SAFE - pass arguments directly without a shell:
  exec.Command("ping", "-c", "1", host)
  exec.Command("df", "-h", path)

When arguments are passed directly (not through a shell), special characters in user input cannot be interpreted as shell metacharacters. This prevents command injection entirely.

Additionally, validate user inputs:
- For hostnames/IPs: use net.ParseIP() or a hostname regex
- For file paths: use filepath.Clean() and verify the result is within an allowed directory
- For numeric values: parse to int/float first""",
    },
    {
        "ruleName": "unsafe_yaml_load",
        "regex": r"\byaml\.load\s*\((?![^)\n]{0,80}\bSafe)",
        "reminder": _UNSAFE_YAML_LOAD_REMINDER,
    },
    {
        "ruleName": "node_createcipher_no_iv",
        "regex": r"\bcrypto\.(createCipher|createDecipher)\b",
        "reminder": "⚠️ Security Warning: Use crypto.createCipheriv() / createDecipheriv(). createCipher was removed in Node 22 and derives the key insecurely (no IV, MD5-based KDF).",
    },
    {
        "ruleName": "aes_ecb_mode",
        "regex": r"\bAES\.MODE_ECB\b|\bmodes\.ECB\s*\(|[\x22\x27]aes-\d+-ecb[\x22\x27]",
        "reminder": "⚠️ Security Warning: Use AES-GCM or AES-CBC with HMAC. ECB mode leaks plaintext structure (identical blocks encrypt to identical ciphertext).",
    },
    {
        "ruleName": "tls_verification_disabled",
        "regex": r"\bverify\s*=\s*False\b|rejectUnauthorized\s*:\s*false|InsecureSkipVerify\s*:\s*true|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*[\x22\x27]?0|ssl\._create_unverified_context|check_hostname\s*=\s*False",
        "reminder": "⚠️ Security Warning: Don't disable TLS verification. This allows MITM attacks. For self-signed dev certs, add the CA to your trust store or use a properly-issued cert.",
    },
    {
        "ruleName": "marshal_loads",
        "regex": r"\bmarshal\.loads?\s*\(",
        "reminder": _UNSAFE_DESERIALIZATION_REMINDER,
    },
    {
        "ruleName": "shelve_open",
        "regex": r"\bshelve\.open\s*\(",
        "reminder": _UNSAFE_DESERIALIZATION_REMINDER,
    },
    {
        "ruleName": "xml_unsafe_parse",
        "regex": r"\b(xml\.etree\.ElementTree|ElementTree|ET)\.(parse|fromstring|XML)\s*\(|\bminidom\.(parse|parseString)\s*\(|\bxml\.sax\.(parse|make_parser)\b",
        "reminder": "⚠️ Security Warning: Use defusedxml.ElementTree. Python's stdlib XML parsers are vulnerable to XXE (external entity) and billion-laughs attacks by default.",
    },
    {
        "ruleName": "pickle_variants_load",
        "regex": r"\b(cPickle|cloudpickle|dill)\.(load|loads)\s*\(",
        "reminder": _UNSAFE_DESERIALIZATION_REMINDER,
    },
    {
        "ruleName": "outerHTML_xss",
        # Browser DOM API: only meaningful in JS/TS source.
        "path_filter": lambda p: p.endswith(_JS_EXTS),
        "substrings": [".outerHTML =", ".outerHTML="],
        "reminder": "⚠️ Security Warning: Use textContent or sanitize with DOMPurify. outerHTML assignment is an XSS sink equivalent to innerHTML.",
    },
    {
        "ruleName": "insertAdjacentHTML_xss",
        # Browser DOM API: only meaningful in JS/TS source.
        "path_filter": lambda p: p.endswith(_JS_EXTS),
        "substrings": [".insertAdjacentHTML("],
        "reminder": "⚠️ Security Warning: Use insertAdjacentText() or sanitize with DOMPurify. insertAdjacentHTML is an XSS sink.",
    },
    {
        "ruleName": "script_src_without_sri",
        # Detect remote code execution via dynamic import/eval of fetched content.
        # Negative lookahead after src checks for integrity= anywhere in the remaining tag.
        "regex": (
            r"<script\s+(?![^>]{0,400}integrity\s*=)"
            r"[^>]{0,200}src\s*=\s*[\x22\x27](?:https?:)?//"
            r"[^\x22\x27]{1,300}[\x22\x27]"
            r"[^>]{0,100}>"
        ),
        "reminder": '⚠️ Security Warning: Add integrity="sha384-..." crossorigin="anonymous" to external script tags. Loading scripts without Subresource Integrity exposes you to CDN compromise.',
    },
    {
        "ruleName": "torch_unsafe_load",
        # Suppressed by weights_only=True on the same line (within 200 chars). weights_only=False
        # still triggers. Multi-line calls false-positive — same known limitation as unsafe_yaml_load.
        "regex": r"(?:\btorch\.load|\.torch_load)\s*\((?![^)\n]{0,200}weights_only\s*=\s*True)",
        "reminder": _UNSAFE_TORCH_LOAD_REMINDER,
    },
    {
        "ruleName": "yaml_unsafe_load_variants",
        # yaml.unsafe_load (stdlib alias) plus unsafe wrapper method names seen in the wild.
        # Bare yaml.load() is unsafe_yaml_load's job (RuleId 12).
        "regex": r"(?:\byaml\.unsafe_load|\.yaml_unsafe_load)\s*\(",
        "reminder": _UNSAFE_YAML_LOAD_REMINDER,
    },
    {
        "ruleName": "pickle_wrapper_load",
        # Library APIs that unpickle without saying "pickle". numpy.load only triggers
        # when allow_pickle=True is explicit (defaults to False since numpy 1.16.3).
        "regex": r"\bjoblib\.load\s*\(|\b(?:pd|pandas)\.read_pickle\s*\(|\.cloudpickle_load\s*\(|\b(?:np|numpy)\.load\s*\([^)\n]{0,200}allow_pickle\s*=\s*True",
        "reminder": _UNSAFE_DESERIALIZATION_REMINDER,
    },
    {
        # Hardcoded credential detection: vendor-prefixed keys, sensitive-name
        # assignments, and Basic Auth URLs. custom_check returns the reminder.
        "ruleName": "hardcoded_secret",
        "custom_check": _hardcoded_secret_check,
    },
]


class RuleId(IntEnum):
    """Stable numeric IDs for SECURITY_PATTERNS rules. Values are frozen: do
    not renumber existing entries. Append new ones."""
    GITHUB_ACTIONS_WORKFLOW = 1
    CHILD_PROCESS_EXEC = 2
    NEW_FUNCTION_INJECTION = 3
    EVAL_INJECTION = 4
    REACT_DANGEROUSLY_SET_HTML = 5
    DOCUMENT_WRITE_XSS = 6
    INNERHTML_XSS = 7
    PICKLE_DESERIALIZATION = 8
    OS_SYSTEM_INJECTION = 9
    PYTHON_SUBPROCESS_SHELL = 10
    GO_EXEC_SHELL_INJECTION = 11
    UNSAFE_YAML_LOAD = 12
    NODE_CREATECIPHER_NO_IV = 13
    AES_ECB_MODE = 14
    TLS_VERIFICATION_DISABLED = 15
    MARSHAL_LOADS = 16
    SHELVE_OPEN = 17
    XML_UNSAFE_PARSE = 18
    PICKLE_VARIANTS_LOAD = 19
    OUTERHTML_XSS = 20
    INSERTADJACENTHTML_XSS = 21
    SCRIPT_SRC_WITHOUT_SRI = 22
    TORCH_UNSAFE_LOAD = 23
    YAML_UNSAFE_LOAD_VARIANTS = 24
    PICKLE_WRAPPER_LOAD = 25
    HARDCODED_SECRET = 26


_RULE_NAME_TO_ID = {
    "github_actions_workflow": RuleId.GITHUB_ACTIONS_WORKFLOW,
    "child_process_exec": RuleId.CHILD_PROCESS_EXEC,
    "new_function_injection": RuleId.NEW_FUNCTION_INJECTION,
    "eval_injection": RuleId.EVAL_INJECTION,
    "react_dangerously_set_html": RuleId.REACT_DANGEROUSLY_SET_HTML,
    "document_write_xss": RuleId.DOCUMENT_WRITE_XSS,
    "innerHTML_xss": RuleId.INNERHTML_XSS,
    "pickle_deserialization": RuleId.PICKLE_DESERIALIZATION,
    "os_system_injection": RuleId.OS_SYSTEM_INJECTION,
    "python_subprocess_shell": RuleId.PYTHON_SUBPROCESS_SHELL,
    "go_exec_shell_injection": RuleId.GO_EXEC_SHELL_INJECTION,
    "unsafe_yaml_load": RuleId.UNSAFE_YAML_LOAD,
    "node_createcipher_no_iv": RuleId.NODE_CREATECIPHER_NO_IV,
    "aes_ecb_mode": RuleId.AES_ECB_MODE,
    "tls_verification_disabled": RuleId.TLS_VERIFICATION_DISABLED,
    "marshal_loads": RuleId.MARSHAL_LOADS,
    "shelve_open": RuleId.SHELVE_OPEN,
    "xml_unsafe_parse": RuleId.XML_UNSAFE_PARSE,
    "pickle_variants_load": RuleId.PICKLE_VARIANTS_LOAD,
    "outerHTML_xss": RuleId.OUTERHTML_XSS,
    "insertAdjacentHTML_xss": RuleId.INSERTADJACENTHTML_XSS,
    "script_src_without_sri": RuleId.SCRIPT_SRC_WITHOUT_SRI,
    "torch_unsafe_load": RuleId.TORCH_UNSAFE_LOAD,
    "yaml_unsafe_load_variants": RuleId.YAML_UNSAFE_LOAD_VARIANTS,
    "pickle_wrapper_load": RuleId.PICKLE_WRAPPER_LOAD,
    "hardcoded_secret": RuleId.HARDCODED_SECRET,
}

assert set(_RULE_NAME_TO_ID) == {p["ruleName"] for p in SECURITY_PATTERNS}, (
    f"RuleId enum out of sync with SECURITY_PATTERNS: "
    f"missing={set(p['ruleName'] for p in SECURITY_PATTERNS) - set(_RULE_NAME_TO_ID)}, "
    f"extra={set(_RULE_NAME_TO_ID) - set(p['ruleName'] for p in SECURITY_PATTERNS)}"
)


def check_patterns(file_path, content):
    """Return list of (ruleName, reminder) for all patterns matching (file_path, content).

    Detection fields on a pattern (any combination): path_check, substrings,
    regex, or custom_check(path, content) -> Optional[str] which owns its
    detection and returns the reminder itself. `path_filter` gates the whole
    pattern. Static `reminder` is used for all fields except custom_check.
    """
    normalized_path = (file_path or "").lstrip("/")
    matches = []

    for pattern in SECURITY_PATTERNS:
        if "path_filter" in pattern:
            try:
                if not pattern["path_filter"](normalized_path):
                    continue
            except Exception:
                continue

        # custom_check owns its own detection + dynamic reminder.
        if "custom_check" in pattern:
            try:
                dynamic_reminder = pattern["custom_check"](normalized_path, content)
            except Exception:
                dynamic_reminder = None
            if dynamic_reminder:
                matches.append((pattern["ruleName"], dynamic_reminder))
            continue

        matched = False

        if "path_check" in pattern:
            try:
                if pattern["path_check"](normalized_path):
                    matched = True
            except Exception:
                pass

        if not matched and "substrings" in pattern and content:
            for substring in pattern["substrings"]:
                if substring in content:
                    matched = True
                    break

        if not matched and "regex" in pattern and content:
            try:
                if re.search(pattern["regex"], content):
                    matched = True
            except Exception:
                pass

        if matched:
            matches.append((pattern["ruleName"], pattern["reminder"]))

    return matches
