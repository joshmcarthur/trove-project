from .command_registry import CommandRegistry
from .event_bus import EventBus
from .service_registry import ServiceRegistry


class Trove:
    def __init__(self) -> None:
        self.bus = EventBus()
        self.services = ServiceRegistry()
        self.commands = CommandRegistry()
