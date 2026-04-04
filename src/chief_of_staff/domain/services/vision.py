from __future__ import annotations

import base64
import json

import structlog
from openai import AsyncOpenAI

logger = structlog.get_logger()

VISION_SYSTEM = """\
You are a visual analyst for a personal assistant. Analyze the image and extract structured information.

**Today's date is {today}.**

Determine what TYPE of image this is and extract relevant data:

- **receipt**: shopping receipt, bill, invoice. Extract total, merchant, items, date.
- **whiteboard**: whiteboard, notebook, handwritten notes. Transcribe the content.
- **screenshot**: app screenshot, chat screenshot, document screenshot. Extract text and action items.
- **document**: formal document, PDF, contract, form. Summarize key points.
- **photo**: general photo, scene, object. Describe briefly.

Return ONLY valid JSON:
{{
  "image_type": "receipt|whiteboard|screenshot|document|photo",
  "extracted_text": "Full transcription of any text in the image",
  "summary": "Brief description of what the image contains",
  "suggested_category": "expense|idea|task|project|reference|journal|uncategorized",
  "suggested_note": {{
    "title": "Short title for this as a note",
    "body": "Full structured content to save as a note"
  }},
  "extracted_data": {{
    "amount": 50.0,
    "currency": "USD",
    "merchant": "Store name",
    "items": ["item1", "item2"],
    "date": "YYYY-MM-DD",
    "expense_category": "food|transport|rent|health|entertainment|subscriptions|utilities|shopping|other"
  }}
}}

**Rules:**
- If it's a receipt, ALWAYS populate extracted_data with amount, merchant, items
- If it's text (whiteboard/screenshot/document), put the transcription in extracted_text
- suggested_category should reflect what the user probably wants to do with this
- Keep the note title under 80 chars
- Be concise but complete
"""


class VisionService:
    """GPT-5.4 vision for image analysis and extraction."""

    def __init__(self, api_key: str, model: str = "gpt-5.4") -> None:
        self._client = AsyncOpenAI(api_key=api_key)
        self._model = model

    async def analyze(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> dict:
        """Send image to GPT-5.4 vision and return structured analysis."""
        from datetime import UTC, datetime

        today = datetime.now(UTC).strftime("%Y-%m-%d (%A)")
        system = VISION_SYSTEM.format(today=today)

        image_b64 = base64.b64encode(image_bytes).decode()
        data_url = f"data:{mime_type};base64,{image_b64}"

        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": system},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Analyze this image and return the structured JSON."},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    },
                ],
                max_completion_tokens=1500,
                temperature=0.2,
            )
        except Exception as e:
            logger.exception("vision_failed")
            return {
                "image_type": "photo",
                "extracted_text": "",
                "summary": f"Failed to analyze image: {e}",
                "suggested_category": "uncategorized",
                "suggested_note": {"title": "Image", "body": "Failed to analyze"},
                "extracted_data": {},
            }

        content = response.choices[0].message.content or ""
        content = content.strip()
        if content.startswith("```"):
            content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()

        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            logger.warning("vision_parse_failed", raw=content[:300])
            return {
                "image_type": "photo",
                "extracted_text": content[:500],
                "summary": "Image processed but JSON parse failed",
                "suggested_category": "uncategorized",
                "suggested_note": {"title": "Image", "body": content[:500]},
                "extracted_data": {},
            }

        logger.info(
            "vision_analyzed",
            image_type=parsed.get("image_type"),
            category=parsed.get("suggested_category"),
            model=self._model,
        )
        return parsed
