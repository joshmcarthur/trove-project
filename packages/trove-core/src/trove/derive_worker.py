import math
import pickle
import sys
from functools import partial
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from .models import Item
from .plugin_registry import _import_local
from .processor import Processor
from .processor_context import ProcessorContext
from .result import Result
from .transient_error import TransientError


def describe_run(processor: Processor) -> tuple[bytes, str | None]:
    run = processor.run
    target = run
    while isinstance(target, partial):
        target = target.func
    module_name = getattr(target, "__module__", type(target).__module__)
    local_path = None
    if module_name.startswith("trove_plugins."):
        package_name = ".".join(module_name.split(".")[:2])
        package = sys.modules.get(package_name)
        paths = getattr(package, "__path__", ())
        if not paths:
            raise ValueError(f"local processor package not found: {package_name}")
        local_path = str(Path(paths[0]).resolve())
    try:
        serialized = pickle.dumps(run)
    except (AttributeError, pickle.PicklingError, TypeError) as error:
        raise ValueError("processor run must be pickleable") from error
    return serialized, local_path


def run_worker(
    connection: Connection,
    descriptor: tuple[bytes, str | None],
    item_data: dict[str, Any],
    values: dict[str, Any],
    options: dict[str, Any],
    type_catalogue: list[dict[str, object]],
    directory: str,
) -> None:
    try:
        serialized, local_path = descriptor
        if local_path is not None:
            _import_local(Path(local_path))
        run = pickle.loads(serialized)
        item = Item.model_validate(item_data)
        context = ProcessorContext(
            item.id, values, options, type_catalogue, connection, directory
        )
        result = run(item, context)
        if result is None:
            result = Result()
        if not isinstance(result, Result):
            raise TypeError("processor must return Result or None")
        connection.send(("result", result))
    except TransientError as error:
        delay = error.retry_after
        try:
            if delay is not None:
                if isinstance(delay, bool) or not isinstance(delay, (int, float)):
                    raise ValueError("invalid retry_after")
                delay = float(delay)
                if not math.isfinite(delay) or delay < 0:
                    raise ValueError("invalid retry_after")
        except (OverflowError, ValueError):
            connection.send(("permanent", "invalid retry_after"))
            return
        connection.send(("transient", repr(error), delay))
    except Exception as error:
        connection.send(("permanent", repr(error)))
    finally:
        connection.close()
