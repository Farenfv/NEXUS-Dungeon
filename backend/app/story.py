"""Story-tree helpers. An adventure's messages form a tree via parent_id;
`Adventure.head_id` marks the leaf of the active branch."""

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Adventure, Message
from .schemas import StoryNode, StoryOut


class StoryTree:
    def __init__(self, messages: list[Message]):
        self.by_id = {m.id: m for m in messages}
        self.children: dict[str | None, list[Message]] = defaultdict(list)
        # SQLite returns naive datetimes; freshly created objects are aware.
        for m in sorted(messages, key=lambda m: m.created_at.replace(tzinfo=None)):
            self.children[m.parent_id].append(m)

    def path_to(self, node_id: str | None) -> list[Message]:
        path = []
        seen = set()
        cur = self.by_id.get(node_id) if node_id else None
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            path.append(cur)
            cur = self.by_id.get(cur.parent_id) if cur.parent_id else None
        path.reverse()
        return path

    def siblings(self, node: Message) -> list[Message]:
        return self.children[node.parent_id]

    def latest_leaf(self, node_id: str) -> str:
        """Follow the most recently created child down to a leaf — returns you
        to wherever that branch was last left."""
        cur = node_id
        while self.children.get(cur):
            cur = self.children[cur][-1].id
        return cur


async def load_path(session: AsyncSession, adventure_id: str, head_id: str | None) -> list[Message]:
    """Load only the selected ancestors. UNION also terminates on a damaged cycle."""
    if not head_id:
        return []
    links = select(Message.id, Message.parent_id).where(
        Message.adventure_id == adventure_id, Message.id == head_id).cte(recursive=True)
    links = links.union(select(Message.id, Message.parent_id).join(
        links, Message.id == links.c.parent_id).where(Message.adventure_id == adventure_id))
    rows = await session.scalars(select(Message).join(links, Message.id == links.c.id))
    by_id = {m.id: m for m in rows}
    path = []
    while head_id in by_id:
        node = by_id.pop(head_id)
        path.append(node)
        head_id = node.parent_id
    return path[::-1]


async def load_tree(session: AsyncSession, adventure_id: str) -> StoryTree:
    result = await session.execute(select(Message).where(Message.adventure_id == adventure_id))
    return StoryTree(list(result.scalars().all()))


def story_out(adv: Adventure, tree: StoryTree) -> StoryOut:
    path = tree.path_to(adv.head_id)
    nodes = []
    for m in path:
        sibs = tree.siblings(m)
        nodes.append(
            StoryNode(
                **{k: getattr(m, k) for k in ("id", "adventure_id", "parent_id", "role", "action_type", "content", "seq", "created_at")},
                sibling_ids=[s.id for s in sibs],
                sibling_index=next(i for i, s in enumerate(sibs) if s.id == m.id),
            )
        )
    can_redo = bool(tree.children.get(adv.head_id)) if adv.head_id else bool(tree.children.get(None))
    return StoryOut(head_id=adv.head_id, path=nodes, can_redo=can_redo)


def _player_action(node: Message) -> bool:
    # A saved user/continue node is a standalone mechanics record, not a
    # player action awaiting a narrator reply.
    return node.role == "user" and node.action_type in ("do", "say", "story")


def undo_target(tree: StoryTree, head_id: str | None) -> str | None:
    """Step back one turn: an AI reply goes back together with the player
    action that prompted it."""
    if not head_id or head_id not in tree.by_id:
        return None
    head = tree.by_id[head_id]
    parent = tree.by_id.get(head.parent_id) if head.parent_id else None
    if head.role == "ai" and parent is not None and _player_action(parent):
        return parent.parent_id
    return head.parent_id


def redo_target(tree: StoryTree, head_id: str | None) -> str | None:
    kids = tree.children.get(head_id)
    if not kids:
        return head_id
    nxt = kids[-1]
    # Redo a whole turn: player action + the reply to it.
    replies = tree.children.get(nxt.id)
    if _player_action(nxt) and replies and replies[-1].role == "ai":
        return replies[-1].id
    return nxt.id
