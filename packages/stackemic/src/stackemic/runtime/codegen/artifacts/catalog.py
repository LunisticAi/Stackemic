from __future__ import annotations

from typing import Any, Dict, List, Type


class ArtefactCatalog:
    """Maps artefact template classes to generated artefact stack classes."""

    def __init__(self) -> None:
        self._mapping: Dict[Type[Any], List[Type[Any]]] = {}

    def register(self, template_cls: Type[Any], generated_cls: Type[Any]) -> None:
        if template_cls not in self._mapping:
            self._mapping[template_cls] = []
        self._mapping[template_cls].append(generated_cls)

    def resolve(self, template_cls: Type[Any]) -> List[Type[Any]]:
        return list(self._mapping.get(template_cls, []))

    def discard(self, generated_cls: Type[Any]) -> None:
        for template_cls in list(self._mapping):
            remaining = [cls for cls in self._mapping[template_cls] if cls is not generated_cls]
            if remaining:
                self._mapping[template_cls] = remaining
            else:
                del self._mapping[template_cls]

    def merge_from(self, other: "ArtefactCatalog") -> None:
        if not isinstance(other, ArtefactCatalog):
            raise TypeError("ArtefactCatalog.merge_from() expects an ArtefactCatalog.")
        for template_cls, generated_classes in other._mapping.items():
            for generated_cls in generated_classes:
                self.register(template_cls, generated_cls)

    def __repr__(self) -> str:
        return f"ArtefactCatalog({len(self._mapping)} templates)"
