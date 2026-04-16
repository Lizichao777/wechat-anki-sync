#!/usr/bin/env python3
"""Small AnkiConnect client for local note synchronization."""

from __future__ import annotations

from dataclasses import dataclass

import requests


ANKI_CONNECT_VERSION = 5
DEFAULT_ANKI_CONNECT_URL = "http://127.0.0.1:8765"


class AnkiConnectError(RuntimeError):
    """Raised when AnkiConnect fails or is unavailable."""


@dataclass(frozen=True)
class AnkiModelBinding:
    model_name: str
    front_field: str
    back_field: str


class AnkiConnectClient:
    def __init__(self, endpoint: str = DEFAULT_ANKI_CONNECT_URL, timeout: int = 30) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout

    def invoke(self, action: str, params: dict | None = None):
        payload = {
            "action": action,
            "version": ANKI_CONNECT_VERSION,
        }
        if params:
            payload["params"] = params

        try:
            response = requests.post(self.endpoint, json=payload, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise AnkiConnectError(
                "Failed to connect to AnkiConnect. Make sure Anki is running, "
                "AnkiConnect is installed, and the local API is reachable at "
                f"{self.endpoint}."
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise AnkiConnectError("AnkiConnect returned a non-JSON response.") from exc

        if "error" not in body or "result" not in body:
            raise AnkiConnectError("AnkiConnect returned an unexpected payload shape.")

        if body["error"]:
            raise AnkiConnectError(f"AnkiConnect action '{action}' failed: {body['error']}")

        return body["result"]

    def ensure_ready(self) -> None:
        self.invoke("version")

    def deck_names(self) -> list[str]:
        return self.invoke("deckNames") or []

    def model_names(self) -> list[str]:
        return self.invoke("modelNames") or []

    def model_field_names(self, model_name: str) -> list[str]:
        return self.invoke("modelFieldNames", {"modelName": model_name}) or []

    def can_add_notes(self, notes: list[dict]) -> list[bool]:
        return self.invoke("canAddNotes", {"notes": notes}) or []

    def add_note(self, note: dict) -> int | None:
        return self.invoke("addNote", {"note": note})

    def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
        self.invoke("updateNoteFields", {"note": {"id": note_id, "fields": fields}})

    def add_tags(self, note_ids: list[int], tags: str) -> None:
        if note_ids:
            self.invoke("addTags", {"notes": note_ids, "tags": tags})

    def remove_tags(self, note_ids: list[int], tags: str) -> None:
        if note_ids:
            self.invoke("removeTags", {"notes": note_ids, "tags": tags})

    def find_notes(self, query: str) -> list[int]:
        return self.invoke("findNotes", {"query": query}) or []

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        if not note_ids:
            return []
        return self.invoke("notesInfo", {"notes": note_ids}) or []

    def store_media_file(self, filename: str, data_b64: str) -> None:
        self.invoke("storeMediaFile", {"filename": filename, "data": data_b64})

    def change_deck(self, card_ids: list[int], deck_name: str) -> None:
        if card_ids:
            self.invoke("changeDeck", {"cards": card_ids, "deck": deck_name})

    def suspend(self, card_ids: list[int]) -> None:
        if card_ids:
            self.invoke("suspend", {"cards": card_ids})

    def unsuspend(self, card_ids: list[int]) -> None:
        if card_ids:
            self.invoke("unsuspend", {"cards": card_ids})

    def sync(self) -> None:
        self.invoke("sync")

    def resolve_model_binding(self, preferred_model: str | None = None) -> AnkiModelBinding:
        if preferred_model:
            field_names = self.model_field_names(preferred_model)
            if len(field_names) < 2:
                raise AnkiConnectError(
                    f"Requested Anki model '{preferred_model}' has fewer than two fields."
                )
            return AnkiModelBinding(
                model_name=preferred_model,
                front_field=field_names[0],
                back_field=field_names[1],
            )

        ranked: list[tuple[tuple[int, int, int, str], AnkiModelBinding]] = []
        for model_name in self.model_names():
            field_names = self.model_field_names(model_name)
            if len(field_names) < 2:
                continue
            rank = (
                0 if len(field_names) == 2 else 1,
                0 if model_name == "Basic" else 1,
                0 if model_name.startswith("问答题") else 1,
                0 if field_names[:2] in (["Front", "Back"], ["正面", "背面"]) else 1,
                model_name.lower(),
            )
            ranked.append(
                (
                    rank,
                    AnkiModelBinding(
                        model_name=model_name,
                        front_field=field_names[0],
                        back_field=field_names[1],
                    ),
                )
            )

        if not ranked:
            raise AnkiConnectError(
                "Could not find an Anki note type with at least two fields."
            )

        ranked.sort(key=lambda item: item[0])
        return ranked[0][1]

    def resolve_base_deck(self, preferred_deck: str | None = None) -> str:
        deck_names = self.deck_names()
        if not deck_names:
            raise AnkiConnectError("No Anki decks were found in the current profile.")

        if preferred_deck:
            if preferred_deck not in deck_names:
                raise AnkiConnectError(
                    f"Requested base deck '{preferred_deck}' was not found in Anki."
                )
            return preferred_deck

        if "Default" in deck_names:
            return "Default"

        return sorted(deck_names)[0]
