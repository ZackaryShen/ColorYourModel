"""Separate the underlying body segment from the surface being colored."""

BODY = ('head', 'neck', 'torso', 'arm', 'hand', 'leg', 'foot')
EXTERNAL = ('effect', 'prop', 'base')

LAYER_GUIDE = """Classify TWO dimensions. body is the underlying anatomical segment:
head, neck, torso, arm, hand, leg, foot, none or unknown. surface is what is exposed:
skin, clothing, armor, hair, shoe, effect, prop, base or unknown.
Trace joints in the whole figure before classifying the visible surface. A limb can
touch the ground or pass behind a separate wisp. Check the ends, not just its silhouette.
Bare shin = leg/skin, trouser leg = leg/clothing, sleeve = arm/clothing, glove =
hand/clothing, gauntlet = hand/armor, exposed fingers = hand/skin. The wrist separates
hand from arm. A shoe including its heel, sole and upper is foot/shoe. Distinguish
a bare foot (foot/skin) from its footwear. A helmet is head/armor, hair alone is
head/hair, a whole head with face and attached neck or hair is head/skin.
Use none only for independent objects: none/effect (smoke or energy), none/prop
(held equipment), none/base (support). Use unknown for a genuinely unclear dimension."""


def valid_pair(body, surface):
    if not isinstance(body, str) or not isinstance(surface, str):
        return False
    if body == 'none':
        return surface in EXTERNAL
    return body in BODY and (surface in ('skin', 'clothing', 'armor') or
                             (body, surface) in [('foot', 'shoe'), ('head', 'hair')])


def patch_role(record):
    body, surface = record.get('body'), record.get('surface')
    return f'{body}/{surface}' if valid_pair(body, surface) else None


def layer_scope(roles):
    """Choose a joint or material boundary. Never join distant limbs by fabric."""
    if 'none/effect' in roles:
        return 'none/effect', {'none/effect'}
    if 'head/hair' in roles and 'head/skin' in roles:
        return 'head/hair', {'head/hair'}
    if 'head/skin' in roles and any(r.startswith('torso/') for r in roles):
        return 'head/skin', {'head/skin', 'neck/skin'}
    # A single limb may have exposed skin next to a glove or partial armor.
    # Split the visible layer before attempting a joint across both surfaces.
    for part in BODY:
        if part + '/skin' in roles:
            for cover in ('armor', 'clothing', 'shoe'):
                if part + '/' + cover in roles:
                    return part + '/' + cover, {part + '/' + cover}
    for segment, support in [('leg', 'foot/'), ('hand', 'arm/')]:
        if any(r.startswith(support) for r in roles):
            candidates = [r for r in roles if r.startswith(segment + '/')]
            if len(candidates) == 1:
                return candidates[0], set(candidates)
    # With no clear joint, prefer an independently paintable exterior detail.
    for surface in ('armor', 'prop', 'shoe', 'clothing', 'base'):
        matches = [r for r in roles if r.endswith('/' + surface)]
        if len(matches) == 1:
            return matches[0], set(matches)
    return None
