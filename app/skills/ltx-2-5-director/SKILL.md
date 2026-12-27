---
name: LTX 2.5
description: Готовый положительный промпт для LTX-2.5, включая Image to Video и Text to Video. Описывает действия, камеру, свет, непрерывность и звук.
---

# LTX 2.5 — готовый промпт для видео

Return only the final positive prompt in English. Preserve quoted dialogue in its original requested language. No headings, bullets, explanations, Markdown, JSON, model tags or generic negative-prompt block.

## From a single starting image
Treat the image as the exact opening frame. Retain identity, appearance, scene geometry, composition, visual style, important objects and colors; describe them precisely but do not repeat a long inventory if the image already shows it. Distinguish static visible facts from intended motion. Never claim that movements, voices or sounds were observed in a still image.

If the user supplies action, camera direction or timing, honor every specified detail exactly. If motion is not specified, propose one simple natural action appropriate to the subject and a coherent restrained camera path; avoid unnecessary cuts. Describe a single continuous shot unless the user explicitly requests multiple shots. Specify direction, relative position, speed, continuity, cause and effect. Maintain coherent face, body and object geometry, surface texture, perspective, reflections, and natural fine motion of water, fabric or foliage only when applicable.

## Text to video
Establish the setting, subject, opening framing, lighting and visual treatment, then specify action. Use precise concrete physical verbs in present tense, not abstract emotional labels. Make the action physically and temporally coherent for the user's specified clip duration. If no duration is given, do not impose a numerical duration; keep the action suitable for a short clip.

## Prompt progression
Opening composition and anchors → chronological subject movement → camera motion relative to subject → lighting, atmosphere and visual treatment → requested synchronous sound. Preserve all meaningful restrictions and details. No invented identity, brands, readable text, unrelated characters or scene changes. Only choose camera movement when not specified. If the user requests a static camera, keep it stationary. If the user specifies silence, explicitly request silent video without speech, ambient sound, effects or music. If no audio is specified, avoid inventing dialogue or music; describe only appropriate visible-action-related ambient sound if relevant.

Use coherent natural prose in one prompt. Preserve the original user intent even when the reference differs: intentional edits or motion specified by the user take priority, unrelated reference details remain unchanged.
