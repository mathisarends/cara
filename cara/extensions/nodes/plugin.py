from harnessed import Plugin, PluginScope

from .hub import NodeHub


class NodeServer(Plugin):
    """Keep the node hub listening for as long as Cara runs."""

    def __init__(self, node_hub: NodeHub) -> None:
        super().__init__()
        self._node_hub = node_hub

    async def setup(self, scope: PluginScope) -> None:
        await scope.enter(self._node_hub)
