"""The classifier: gives a command its risk class (PRD §8.4)."""

from app.gateway.classifier.classify import Classification, classify

__all__ = ["Classification", "classify"]
