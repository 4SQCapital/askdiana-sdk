"""
Auto-discovery of ExtModel subclasses and Flask Blueprints in an extension's packages.
"""

import importlib
import logging
import pkgutil
from types import ModuleType
from typing import Iterator, List, Type

from .models import ExtModel

try:
    from flask import Blueprint
except ImportError:  # Flask is optional (askdiana[app]); only blueprint discovery needs it.
    Blueprint = None

logger = logging.getLogger(__name__)


def discover_models(package_name: str) -> List[Type[ExtModel]]:
    """Import all modules in *package_name* and collect ExtModel subclasses.

    Args:
        package_name: Dotted package path, e.g. ``"my_extension.models"``.

    Returns:
        List of ExtModel subclass types found in the package.
        Empty list if the package does not exist.
    """
    models = [
        obj
        for module in _iter_modules(package_name, "model")
        for _, obj in sorted(vars(module).items())
        if isinstance(obj, type)
        and issubclass(obj, ExtModel)
        and obj is not ExtModel
        and obj.__module__ == module.__name__
    ]
    if models:
        logger.info("Discovered %d model(s) from %r: %s", len(models), package_name, [m.__name__ for m in models])
    return models


def discover_blueprints(package_name: str) -> list:
    """Import all modules in *package_name* and collect Flask Blueprint instances.

    Args:
        package_name: Dotted package path, e.g. ``"my_extension.controllers"``.

    Returns:
        List of Blueprint instances. Empty list if the package does not exist.
    """
    if Blueprint is None:
        return []
    blueprints = [
        obj
        for module in _iter_modules(package_name, "controller")
        for _, obj in sorted(vars(module).items())
        if isinstance(obj, Blueprint)
    ]
    if blueprints:
        logger.info(
            "Discovered %d blueprint(s) from %r: %s", len(blueprints), package_name, [bp.name for bp in blueprints]
        )
    return blueprints


def _iter_modules(package_name: str, kind: str) -> Iterator[ModuleType]:
    """The package itself, then each of its modules. A module that fails to import is logged and skipped."""
    try:
        package = importlib.import_module(package_name)
    except ImportError:
        logger.debug("%s package %r not found, skipping.", kind.capitalize(), package_name)
        return

    yield package

    for module_info in pkgutil.iter_modules(getattr(package, "__path__", [])):
        full_name = f"{package_name}.{module_info.name}"
        try:
            module = importlib.import_module(full_name)
        except Exception:
            logger.warning("Failed to import %s module %r", kind, full_name, exc_info=True)
            continue
        yield module
