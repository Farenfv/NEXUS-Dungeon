"""Built-in starter scenarios (original content). Seeded once by key; users
can duplicate them but not edit them."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Scenario

BUILTIN_SCENARIOS = [
    {
        "id": "builtin-sunken-lantern",
        "title": "The Sunken Lantern",
        "mode": "adventure",
        "tags": "fantasy, dungeon, mystery",
        "description": "A flooded temple beneath a fishing village has started glowing at night. You go down to find out why.",
        "opening": (
            "The rope ends three feet above black water. Below you, the drowned temple of the Lantern "
            "Keepers swallows the light of your torch, and somewhere deeper a pale green glow pulses "
            "slowly, like breathing.\n\nThe villagers paid you twelve silver to learn what wakes down "
            "here. Old Maren's last words as you climbed down were: \"Whatever it offers you — don't "
            "take it.\"\n\nThe water is cold and waist-deep. A carved archway leads north; to the east, "
            "a stairway rises out of the water toward a collapsed gallery."
        ),
        "plot_essentials": "The player is a hired sellsword. The glow comes from a bound spirit that bargains with intruders. The village is Saltmere.",
        "authors_note": "Atmospheric, tense, a little eerie. Reward careful exploration.",
        "characters": [
            {"name": "Maren", "description": "Elderly net-mender of Saltmere who hired the player.", "personality": "Superstitious, blunt, secretly guilty about something in the temple.", "speech_style": "Short sentences, fisherman's slang.", "is_player": False},
        ],
        "world_entries": [
            {"name": "Lantern Keepers", "kind": "faction", "content": "A vanished order of priests who once kept a great lantern lit to hold back the sea. Their temple sank a century ago.", "keywords": "keepers, priests, order", "always_on": False},
            {"name": "The Glow", "kind": "lore", "content": "A bound spirit trapped in the temple's heart. It offers wishes in exchange for taking its place.", "keywords": "glow, green light, spirit", "always_on": False},
            {"name": "Saltmere", "kind": "location", "content": "Poor fishing village on a grey coast; catches have failed since the glow began.", "keywords": "village", "always_on": False},
        ],
    },
    {
        "id": "builtin-last-train",
        "title": "Last Train to Vesper",
        "mode": "story",
        "tags": "sci-fi, noir, co-writing",
        "description": "Co-write a noir story aboard the final night train out of a city that is being evacuated.",
        "opening": (
            "The last train to Vesper left Platform Nine at 11:52, eight minutes early, which was the "
            "first thing that told Inspector Dalia Reyes something was wrong. The second was the empty "
            "seat in car four, still warm, with a ticket stub that had her own name on it."
        ),
        "plot_essentials": "Third person, past tense, follows Inspector Dalia Reyes. The city of Corran is being evacuated because of a failing orbital mirror.",
        "authors_note": "Noir tone: clipped prose, rain, moral greys.",
        "characters": [
            {"name": "Dalia Reyes", "description": "Tired city inspector on her last case before evacuation.", "personality": "Dry wit, stubborn, notices small things.", "speech_style": "Deadpan.", "is_player": False},
        ],
        "world_entries": [
            {"name": "Corran", "kind": "location", "content": "A rain-soaked megacity beneath a failing orbital mirror; most citizens have already fled.", "keywords": "city, corran", "always_on": True},
        ],
    },
    {
        "id": "builtin-tea-house",
        "title": "The Fox at the Tea House",
        "mode": "roleplay",
        "tags": "roleplay, cozy, folklore",
        "description": "Chat with a sly fox spirit who runs a tea house at the edge of the spirit world.",
        "opening": (
            "Rain drums on the paper lanterns. The tea house should not be here — you are certain the "
            "road ended a mile back — yet the door slides open and a tall figure with copper-red ears "
            "and three lazy tails bows you in.\n\n\"A traveller! And soaked, too. Sit, sit. First cup is "
            "free,\" says the fox, with a smile that is not entirely reassuring. \"The second costs a story.\""
        ),
        "plot_essentials": "The tea house exists between the human and spirit worlds. Kohaku cannot lie outright but loves misleading truths.",
        "authors_note": "Warm, playful, a hint of danger under the charm.",
        "characters": [
            {"name": "Kohaku", "description": "A three-tailed fox spirit who runs the tea house.", "personality": "Charming, teasing, curious about humans, collects stories as payment.", "speech_style": "Elegant, playful, fond of riddles and rhetorical questions.", "is_player": False},
            {"name": "Traveller", "description": "A lost human who wandered off the road.", "personality": "", "speech_style": "", "is_player": True},
        ],
        "world_entries": [
            {"name": "Story payment", "kind": "lore", "content": "Spirits trade in stories, names and memories rather than coin. Giving away your true name is dangerous.", "keywords": "pay, payment, name, price", "always_on": False},
        ],
    },
    {
        "id": "builtin-iron-marches",
        "title": "The Iron Marches",
        "mode": "world",
        "tags": "world sim, politics, frontier",
        "description": "A frontier province caught between three powers. Arrive as the new reeve of a border town and see how the world reacts.",
        "opening": (
            "Your appointment papers are still damp with the Crown's wax when you ride into Hollin's "
            "Ford. The town has had no reeve for four months. The mill is idle, the Ashen Company's "
            "mercenaries drink in the only tavern, and a delegation from the Free Miners is already "
            "waiting at your door."
        ),
        "plot_essentials": "The player is the newly appointed reeve of Hollin's Ford. Winter arrives in about six weeks.",
        "authors_note": "Factions act on their own between scenes. Show consequences of earlier choices.",
        "characters": [
            {"name": "Captain Ilse Varga", "description": "Commander of the Ashen Company mercenaries.", "personality": "Pragmatic, loyal to whoever pays, respects strength.", "speech_style": "Curt, military.", "is_player": False},
            {"name": "Brother Tam", "description": "Elderly priest who has kept the town running unofficially.", "personality": "Kind, cautious, hiding the town's debts.", "speech_style": "Gentle, rambling.", "is_player": False},
        ],
        "world_entries": [
            {"name": "The Crown", "kind": "faction", "content": "Distant monarchy that wants taxes and quiet borders; sends few soldiers.", "keywords": "crown, king, queen", "always_on": False},
            {"name": "Free Miners", "kind": "faction", "content": "Independent miners' guild who want lower tithes and control of the iron pits.", "keywords": "miners, guild, pits", "always_on": False},
            {"name": "Ashen Company", "kind": "faction", "content": "Mercenaries hired by the previous reeve and owed three months' pay.", "keywords": "ashen, mercenaries, company", "always_on": False},
            {"name": "Hollin's Ford", "kind": "location", "content": "Border town of ~600 people at a river crossing; has a mill, a tavern (The Bent Nail), a chapel and iron pits to the north.", "keywords": "hollin, ford, town", "always_on": True},
        ],
    },
]


async def seed_scenarios(session: AsyncSession) -> None:
    existing = set((await session.execute(select(Scenario.id).where(Scenario.builtin.is_(True)))).scalars().all())
    for data in BUILTIN_SCENARIOS:
        if data["id"] not in existing:
            session.add(Scenario(**data, builtin=True))
    await session.commit()
