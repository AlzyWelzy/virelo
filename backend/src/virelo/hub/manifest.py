# SPDX-License-Identifier: AGPL-3.0-or-later
"""The .vpkg package format: manifest and item schemas, semantic versions and licence checks.

A package is a zip archive:

    manifest.json            what the package is and the sha256 of every other file (signed)
    signature.json           optional ed25519 signature over the exact bytes of manifest.json
    items/<kind>/<key>.json  one JSON document per item (agent, automation, template, prompts, knowledge)
    files/knowledge/<key>/…  documents of knowledge seeds

Everything here is pure validation; nothing touches the database or the network.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

FORMAT = "virelo-package/1"
SIGNATURE_FORMAT = "virelo-signature/1"

KINDS = (
    "agent",
    "automation",
    "studio_template",
    "video_template",
    "brand_kit",
    "prompt_library",
    "knowledge",
)
Kind = Literal[
    "agent", "automation", "studio_template", "video_template", "brand_kit", "prompt_library", "knowledge"
]
KIND_DIRS = {
    "agent": "agents",
    "automation": "automations",
    "studio_template": "studio_templates",
    "video_template": "video_templates",
    "brand_kit": "brand_kits",
    "prompt_library": "prompt_libraries",
    "knowledge": "knowledge",
}
KIND_LABELS = {
    "agent": "Agent",
    "automation": "Automation",
    "studio_template": "Studio template",
    "video_template": "Video template",
    "brand_kit": "Brand kit",
    "prompt_library": "Prompt library",
    "knowledge": "Knowledge collection",
}

NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
KEY_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_-]{0,58}[a-z0-9])?$")
# semver.org's regular expression (no leading zeros, optional pre-release and build metadata)
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DOC_EXTENSIONS = (
    ".md",
    ".markdown",
    ".txt",
    ".rst",
    ".pdf",
    ".docx",
    ".pptx",
    ".xlsx",
    ".html",
    ".csv",
    ".json",
)

# ---------------------------------------------------------------------------- licences

# OSI- or FSF-approved licences (SPDX identifiers) that packages commonly use. Anything outside this list
# and the Creative Commons family is refused: a package must say how it may be shared.
OSI_FSF_LICENCES = frozenset(
    {
        "0BSD",
        "AFL-3.0",
        "AGPL-3.0-only",
        "AGPL-3.0-or-later",
        "Apache-1.1",
        "Apache-2.0",
        "APSL-2.0",
        "Artistic-2.0",
        "BSD-1-Clause",
        "BSD-2-Clause",
        "BSD-2-Clause-Patent",
        "BSD-3-Clause",
        "BSD-3-Clause-Clear",
        "BSL-1.0",
        "CDDL-1.0",
        "CECILL-2.1",
        "ECL-2.0",
        "EFL-2.0",
        "EPL-1.0",
        "EPL-2.0",
        "EUPL-1.1",
        "EUPL-1.2",
        "GFDL-1.3-only",
        "GFDL-1.3-or-later",
        "GPL-2.0-only",
        "GPL-2.0-or-later",
        "GPL-3.0-only",
        "GPL-3.0-or-later",
        "HPND",
        "ISC",
        "LGPL-2.1-only",
        "LGPL-2.1-or-later",
        "LGPL-3.0-only",
        "LGPL-3.0-or-later",
        "LPPL-1.3c",
        "MIT",
        "MIT-0",
        "MPL-2.0",
        "MS-PL",
        "MS-RL",
        "MulanPSL-2.0",
        "NCSA",
        "ODbL-1.0",
        "OFL-1.1",
        "OSL-3.0",
        "PostgreSQL",
        "Python-2.0",
        "Unicode-3.0",
        "Unlicense",
        "UPL-1.0",
        "W3C",
        "WTFPL",
        "X11",
        "Zlib",
        "ZPL-2.1",
    }
)
CC_RE = re.compile(r"^CC-(?:BY|BY-SA|BY-NC|BY-ND|BY-NC-SA|BY-NC-ND)-(?:1\.0|2\.0|2\.5|3\.0|4\.0)$")
CC0 = "CC0-1.0"
NON_FREE_CC = ("-NC", "-ND")  # Creative Commons, but not a free-culture licence


def licence_problem(expr: str) -> str | None:
    """None if `expr` is an accepted SPDX identifier or a simple `A OR B` / `A AND B` expression of them."""
    if not expr or len(expr) > 200:
        return "a licence is required (an SPDX identifier such as MIT or CC-BY-4.0)"
    parts = re.split(r"\s+(?:OR|AND)\s+", expr.strip().strip("()"))
    for p in parts:
        p = p.strip("() ")
        if p in OSI_FSF_LICENCES or p == CC0 or CC_RE.match(p):
            continue
        return (
            f"'{p}' is not an accepted licence. Use an OSI- or FSF-approved licence or a Creative Commons "
            "licence, written as an SPDX identifier (for example MIT, Apache-2.0, GPL-3.0-or-later, CC-BY-4.0)."
        )
    return None


def licence_warnings(expr: str) -> list[str]:
    if any(tag in expr for tag in NON_FREE_CC):
        return [f"The licence {expr} restricts commercial use or changes; it is not a free-culture licence."]
    return []


# ---------------------------------------------------------------------------- versions


def parse_semver(v: str) -> tuple[int, int, int, tuple[Any, ...]]:
    m = SEMVER_RE.match(v or "")
    if not m:
        raise ValueError(f"'{v}' is not a semantic version (MAJOR.MINOR.PATCH, for example 1.4.0)")
    pre: tuple[Any, ...] = ()
    if m.group(4):
        pre = tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in m.group(4).split("."))
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), pre


def compare_versions(a: str, b: str) -> int:
    """-1, 0 or 1. A pre-release sorts before its release (1.0.0-rc.1 < 1.0.0); build metadata is ignored."""
    pa, pb = parse_semver(a), parse_semver(b)
    ka = (pa[0], pa[1], pa[2], 1 if not pa[3] else 0, pa[3])
    kb = (pb[0], pb[1], pb[2], 1 if not pb[3] else 0, pb[3])
    return (ka > kb) - (ka < kb)


def _semver(v: str) -> str:
    parse_semver(v)
    return v


# ---------------------------------------------------------------------------- items


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


Slug = Annotated[str, Field(min_length=1, max_length=60, pattern=KEY_RE.pattern)]


class AgentItem(_Strict):
    """A custom agent (agents feature). Tools are names from the tool registry; the importer reviews them."""

    name: str = Field(min_length=1, max_length=120)
    slug: Slug
    avatar: str = Field(default="", max_length=16)
    color: str = Field(default="#5b3fe0", pattern=r"^#[0-9a-fA-F]{6}$")
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=20_000)
    tools: list[Annotated[str, Field(max_length=80)]] = Field(default_factory=list, max_length=100)
    approval_tools: list[Annotated[str, Field(max_length=80)]] = Field(default_factory=list, max_length=100)
    # "all": every knowledge collection of the importing workspace; "none"; or keys of knowledge items in
    # this package.
    knowledge: Literal["all", "none"] | list[Slug] = "none"
    temperature: float = Field(default=0.4, ge=0.0, le=1.5)
    max_tokens: int = Field(default=2048, ge=64, le=16_384)
    delegable: bool = False


class AutomationSecretRef(_Strict):
    name: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")
    allowed_hosts: list[Annotated[str, Field(max_length=255)]] = Field(default_factory=list, max_length=20)
    description: str = Field(default="", max_length=500)


class AutomationItem(_Strict):
    """An automation workflow. Never carries secret values: only the names its HTTP steps refer to."""

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    graph: dict[str, Any]
    secrets: list[AutomationSecretRef] = Field(default_factory=list, max_length=50)


class StudioTemplateItem(_Strict):
    """A reusable Studio preset: which generator, a prompt and generation settings."""

    name: str = Field(min_length=1, max_length=200)
    slug: Slug
    description: str = Field(default="", max_length=2000)
    media: Literal["image", "video", "speech"]
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("params")
    @classmethod
    def _params(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(v) > 30:
            raise ValueError("at most 30 parameters")
        for k, val in v.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", k):
                raise ValueError(f"invalid parameter name {k!r}")
            if not isinstance(val, (str, int, float, bool)) or val is None:
                raise ValueError(f"parameter {k!r} must be a string, number or boolean")
            if isinstance(val, str) and len(val) > 5000:
                raise ValueError(f"parameter {k!r} is too long")
        return v


class VideoTemplateItem(_Strict):
    """A creative timeline template. Its clips, audio and captions name placeholders, never files."""

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    preset: str = Field(default="landscape", max_length=40)
    timeline: dict[str, Any]


PackagedFile = Annotated[str, Field(min_length=1, max_length=300)]


class BrandFontItem(_Strict):
    file: PackagedFile
    family: str = Field(min_length=1, max_length=100)
    role: Literal["heading", "body", "caption"] = "body"
    format: Literal["ttf", "otf"] = "ttf"


class BrandKitItem(_Strict):
    """A brand kit: style (palette, tone of voice, captions, watermark), fonts, logos, intro and outro.

    Files live under files/brand_kits/<key>/. Files the exporter could not include (too large, deleted) are
    named in `missing_files`; the importer adds them by hand.
    """

    name: str = Field(min_length=1, max_length=120)
    style: dict[str, Any] = Field(default_factory=dict)
    fonts: list[BrandFontItem] = Field(default_factory=list, max_length=8)
    logo_light: PackagedFile | None = None
    logo_dark: PackagedFile | None = None
    intro: PackagedFile | None = None
    outro: PackagedFile | None = None
    missing_files: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=20)


class Prompt(_Strict):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=20_000)
    tags: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=10)


class PromptLibraryItem(_Strict):
    name: str = Field(min_length=1, max_length=200)
    slug: Slug
    description: str = Field(default="", max_length=2000)
    prompts: list[Prompt] = Field(min_length=1, max_length=500)


class KnowledgeDocumentRef(_Strict):
    title: str = Field(min_length=1, max_length=300)
    file: str | None = Field(default=None, max_length=300)
    url: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _one(self) -> KnowledgeDocumentRef:
        if bool(self.file) == bool(self.url):
            raise ValueError("a document needs exactly one of 'file' or 'url'")
        if self.url and not re.match(r"^https?://", self.url):
            raise ValueError("document URLs must be http(s)")
        if self.file and not self.file.lower().endswith(DOC_EXTENSIONS):
            raise ValueError(f"unsupported document type: {self.file}")
        return self


class KnowledgeItem(_Strict):
    """A knowledge collection seed: a name and documents (files in the package or web pages)."""

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    documents: list[KnowledgeDocumentRef] = Field(default_factory=list, max_length=200)


ITEM_MODELS: dict[str, type[_Strict]] = {
    "agent": AgentItem,
    "automation": AutomationItem,
    "studio_template": StudioTemplateItem,
    "video_template": VideoTemplateItem,
    "brand_kit": BrandKitItem,
    "prompt_library": PromptLibraryItem,
    "knowledge": KnowledgeItem,
}


# ---------------------------------------------------------------------------- manifest


class FileEntry(_Strict):
    path: str = Field(min_length=1, max_length=300)
    sha256: str = Field(pattern=SHA256_RE.pattern)
    size: int = Field(ge=0)


class ContentEntry(_Strict):
    kind: Kind
    key: Slug
    name: str = Field(min_length=1, max_length=200)
    path: str = Field(min_length=1, max_length=300)


class Permissions(_Strict):
    """What the package asks for, as computed by the exporter. Importers recompute it and never trust it."""

    tools: list[str] = Field(default_factory=list, max_length=200)
    sensitive_tools: list[str] = Field(default_factory=list, max_length=200)
    network_hosts: list[str] = Field(default_factory=list, max_length=200)
    secrets: list[str] = Field(default_factory=list, max_length=200)


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    format: Literal["virelo-package/1"] = FORMAT
    name: str = Field(min_length=1, max_length=64)
    version: str = Field(max_length=64)
    licence: str = Field(max_length=200)
    author: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    homepage: str = Field(default="", max_length=500)
    keywords: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=20)
    kinds: list[Kind] = Field(min_length=1, max_length=len(KINDS))
    min_virelo_version: str = Field(default="0.1.0", max_length=64)
    created_at: str = Field(default="", max_length=40)
    generator: str = Field(default="", max_length=100)
    contents: list[ContentEntry] = Field(min_length=1, max_length=500)
    files: list[FileEntry] = Field(default_factory=list, max_length=1000)
    permissions: Permissions = Field(default_factory=Permissions)

    @model_validator(mode="before")
    @classmethod
    def _license_alias(cls, data: Any) -> Any:
        # Accept the US spelling too; the canonical key is "licence".
        if isinstance(data, dict) and "license" in data and "licence" not in data:
            data = dict(data)
            data["licence"] = data.pop("license")
        return data

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError(
                "use 1-64 lower-case letters, digits and '-', starting and ending with a letter or digit"
            )
        return v

    @field_validator("version", "min_virelo_version")
    @classmethod
    def _ver(cls, v: str) -> str:
        return _semver(v)

    @field_validator("licence")
    @classmethod
    def _licence(cls, v: str) -> str:
        if err := licence_problem(v):
            raise ValueError(err)
        return v.strip()

    @field_validator("homepage")
    @classmethod
    def _homepage(cls, v: str) -> str:
        if v and not v.startswith("https://"):
            raise ValueError("the homepage must be an https:// URL")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> Manifest:
        keys = [(c.kind, c.key) for c in self.contents]
        if len(set(keys)) != len(keys):
            raise ValueError("two items of the same kind share a key")
        if set(self.kinds) != {c.kind for c in self.contents}:
            raise ValueError("'kinds' must list exactly the kinds of the items in 'contents'")
        paths = [f.path for f in self.files]
        if len(set(paths)) != len(paths):
            raise ValueError("a file is listed twice")
        listed = set(paths)
        for c in self.contents:
            want = f"items/{KIND_DIRS[c.kind]}/{c.key}.json"
            if c.path != want:
                raise ValueError(f"item {c.kind}:{c.key} must be stored at {want}")
            if c.path not in listed:
                raise ValueError(f"item {c.kind}:{c.key} has no entry in 'files'")
        for p in paths:
            if not (p.startswith(("items/", "files/"))):
                raise ValueError(f"unexpected file {p!r}: package files live under items/ or files/")
        return self


def validate_manifest(raw: Any) -> tuple[Manifest | None, list[str]]:
    """Parse a manifest. Returns (manifest, problems); the manifest is None when it is invalid."""
    if not isinstance(raw, dict):
        return None, ["manifest.json must be a JSON object"]
    try:
        return Manifest.model_validate(raw), []
    except ValidationError as e:
        return None, [_fmt(x) for x in e.errors()[:20]]


def validate_item(kind: str, raw: Any) -> tuple[BaseModel | None, list[str]]:
    model = ITEM_MODELS.get(kind)
    if model is None:
        return None, [f"unknown item kind {kind!r}"]
    try:
        return model.model_validate(raw), []
    except ValidationError as e:
        return None, [_fmt(x) for x in e.errors()[:20]]


def _fmt(err: dict[str, Any]) -> str:
    loc = ".".join(str(x) for x in err.get("loc", ()))
    msg = str(err.get("msg", "invalid")).removeprefix("Value error, ")
    return f"{loc}: {msg}" if loc else msg
