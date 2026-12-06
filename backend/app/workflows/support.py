"""Optional support guard. Neither implementation claims general semantic verification."""
from typing import Protocol


class SupportVerifier(Protocol):
    def verify(self, question: dict, evidence_texts: list[str]) -> tuple[bool, str]: ...


class ManualSupportVerifier:
    def verify(self, question, evidence_texts):
        return True, "pending_human_review"


class ExtractiveSupportVerifier:
    def verify(self, question, evidence_texts):
        text = "\n".join(evidence_texts).casefold()
        supported = question["reference_answer"].casefold() in text and all(p.casefold() in text for p in question["key_points"])
        return supported, "extractive_only"


def support_verifier(mode):
    return ExtractiveSupportVerifier() if mode == "extractive" else ManualSupportVerifier()
