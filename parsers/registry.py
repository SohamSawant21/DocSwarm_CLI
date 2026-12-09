from typing import Callable, Dict, Optional
from parsers.base import LanguageParser


class _ClassOrInstanceMethod:
    """Allows methods to work on both ParserRegistry instances and the class default registry."""

    def __init__(self, func: Callable):
        self.func = func

    def __get__(self, instance, owner=None):
        target = instance if instance is not None else owner.get_default_registry()
        return self.func.__get__(target, owner)


class ParserRegistry:
    """Registry to map file languages to their respective parsers."""

    _default_registry: Optional["ParserRegistry"] = None

    def __init__(self):
        self._parsers: Dict[str, LanguageParser] = {}

    @classmethod
    def get_default_registry(cls) -> "ParserRegistry":
        if cls._default_registry is None:
            cls._default_registry = cls()
        return cls._default_registry

    @_ClassOrInstanceMethod
    def register(self, language: str, parser: LanguageParser):
        self._parsers[language.lower()] = parser

    @_ClassOrInstanceMethod
    def get_parser(self, language: str) -> LanguageParser:
        if not language:
            raise ValueError("No language specified for parsing.")

        parser = self._parsers.get(language.lower())
        if not parser:
            raise NotImplementedError(f"Unsupported language: {language}")

        return parser
