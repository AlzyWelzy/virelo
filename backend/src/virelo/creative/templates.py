# SPDX-License-Identifier: AGPL-3.0-or-later
"""Built-in timeline templates. Workspaces can save their own (table `video_templates`).

A template is a timeline whose clips, audio and captions name placeholders instead of files, and whose text
overlays may contain `{{variables}}`. Creating a project from a template fills them in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from virelo.creative.timeline import Timeline, placeholders, text_variables


@dataclass(frozen=True)
class BuiltinTemplate:
    key: str
    name: str
    description: str
    preset: str
    timeline: dict[str, Any]
    tags: list[str] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        t = Timeline.model_validate(self.timeline)
        return {
            "id": f"builtin:{self.key}",
            "builtin": True,
            "name": self.name,
            "description": self.description,
            "preset": self.preset,
            "timeline": t.model_dump(mode="json"),
            "placeholders": placeholders(t),
            "variables": text_variables(t),
            "tags": self.tags,
            "workspace_id": None,
            "created_at": None,
            "updated_at": None,
        }


BUILTIN: dict[str, BuiltinTemplate] = {
    t.key: t
    for t in (
        BuiltinTemplate(
            key="product-promo-15s",
            name="Product promo (15 s)",
            description="Three product shots with crossfades, a music bed that ducks under the voice-over, "
            "a headline and a call to action.",
            preset="instagram_reels",
            tags=["promo", "social"],
            timeline={
                "clips": [
                    {"id": "shot1", "placeholder": "shot_1", "label": "Hero shot", "duration_s": 5},
                    {
                        "id": "shot2",
                        "placeholder": "shot_2",
                        "label": "Detail",
                        "duration_s": 5,
                        "transition": {"type": "crossfade", "duration_s": 0.5},
                    },
                    {
                        "id": "shot3",
                        "placeholder": "shot_3",
                        "label": "In use",
                        "duration_s": 6,
                        "transition": {"type": "crossfade", "duration_s": 0.5},
                    },
                ],
                "audio": [
                    {"id": "music", "placeholder": "music", "role": "music", "volume": 0.6, "loop": True,
                     "fade_in_s": 0.5, "fade_out_s": 1.5},
                    {"id": "vo", "placeholder": "voiceover", "role": "voiceover", "start_s": 0.5},
                ],
                "overlays": [
                    {"id": "headline", "text": "{{headline}}", "start_s": 0.3, "end_s": 4.5, "position": "top",
                     "size": "xl", "font": "heading"},
                    {"id": "cta", "text": "{{call_to_action}}", "start_s": 11, "end_s": 15, "position": "bottom",
                     "size": "l", "background": True, "font": "heading"},
                ],
                "fit": "smart",
            },
        ),
        BuiltinTemplate(
            key="talking-head-captions",
            name="Talking head with captions",
            description="One camera clip with burned-in captions in the brand's caption style, intro and outro "
            "from the brand kit.",
            preset="vertical",
            tags=["captions", "social"],
            timeline={
                "clips": [{"id": "talk", "placeholder": "camera", "label": "Camera"}],
                "captions": {"placeholder": "subtitles", "mode": "burn"},
                "overlays": [
                    {"id": "name", "text": "{{speaker_name}}", "start_s": 0.5, "end_s": 4, "position": "bottom-left",
                     "size": "m", "background": True, "font": "body"},
                ],
                "fit": "crop",
            },
        ),
        BuiltinTemplate(
            key="slideshow",
            name="Image slideshow",
            description="Four images, four seconds each, with crossfades and music.",
            preset="landscape",
            tags=["images"],
            timeline={
                "clips": [
                    {"id": f"img{i}", "placeholder": f"image_{i}", "duration_s": 4,
                     "transition": {"type": "crossfade" if i > 1 else "cut", "duration_s": 0.8}}
                    for i in range(1, 5)
                ],
                "audio": [{"id": "music", "placeholder": "music", "role": "music", "loop": True, "fade_out_s": 2}],
                "overlays": [{"id": "title", "text": "{{title}}", "start_s": 0.5, "end_s": 3.5, "position": "center",
                              "size": "xl"}],
                "fit": "pad",
            },
        ),
    )
}  # fmt: skip
