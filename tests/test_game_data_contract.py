from game_data import GROWTH_CYCLES, SHOP_ITEMS


def _seed_name(strain: str) -> str:
    return f"{strain} seed"


def test_every_strain_has_a_buyable_seed_at_the_same_level():
    for strain, info in GROWTH_CYCLES.items():
        seed = SHOP_ITEMS.get(_seed_name(strain))
        assert seed is not None, f"no shop seed for strain: {strain}"
        assert seed.get("type") == "seed"
        assert seed.get("level_req") == info.get("level_req"), strain
        assert int(seed.get("cost", 0)) > 0, strain


def test_every_shop_seed_grows_a_real_strain():
    for name, item in SHOP_ITEMS.items():
        if item.get("type") != "seed":
            continue
        strain = name.removesuffix(" seed")
        assert strain in GROWTH_CYCLES, f"shop seed has no strain: {name}"
