"""The recipe photo cards: tool data, text fallback, and the ui:// resource with its CSP."""

import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

import server
from tests.conftest import SECRET, request_error
from tools.recipe_cards import CARD_HTML, CARD_URI, photo_path, recipe_id_from

PATH = "/image/upload/t_web_rdp_recipe_584x480_1_5x/img/recipe/a1"
PHOTO = f"https://assets.tmecosys.com{PATH}"
URL = "https://cookidoo.example/recipes/recipe/en-GB/r100001"
CUSTOM = "01TESTRECIPE00000000000001"


@pytest.fixture
def recipes(fake, monkeypatch):
    """Recipes r100001 and r100002 with ratings; change or remove entries to vary them."""
    found = {
        i: SimpleNamespace(
            id=i,
            name="Test Tomato Soup",
            image=PHOTO,
            url=URL,
            active_time=900,
            total_time=3600,
            difficulty="easy",
            serving_size=4,
        )
        for i in ("r100001", "r100002")
    }

    async def get_recipe_details(recipe_id):
        fake._call("get_recipe_details", recipe_id)
        if recipe_id not in found:
            raise request_error()
        return found[recipe_id]

    found[CUSTOM] = SimpleNamespace(
        id=CUSTOM,
        name="Test Own Bread",
        image=None,
        url=f"https://cookidoo.example/created-recipes/en-GB/{CUSTOM}",
        active_time=600,
        total_time=5400,
        serving_size=8,
    )

    async def get_custom_recipe(recipe_id):
        return await get_recipe_details(recipe_id), []

    monkeypatch.setattr(server._get_service(), "get_custom_recipe", get_custom_recipe)
    monkeypatch.setattr(fake, "get_recipe_details", get_recipe_details)
    monkeypatch.setattr(fake, "_path", lambda name: {"search:home": "search/{locale}"}[name])
    fake.signature_response = {
        "data": [
            {"id": "r100001", "rating": 4.2309, "numberOfRatings": 50},
            {"id": "r100002", "rating": None, "numberOfRatings": 0},
            {"id": "r999999", "rating": 5, "numberOfRatings": 1},
        ]
    }
    return found


async def call(*recipe_ids: str):
    async with Client(server.mcp) as client:
        return await client.call_tool(
            "get_recipe_images", {"recipe_ids": list(recipe_ids or ["r100001"])}
        )


def cards(result) -> list[dict]:
    assert result.structured_content is not None
    return result.structured_content["recipes"]


async def test_returns_data_for_the_card_and_a_text_fallback(recipes):
    result = await call(" r100001 ")
    assert result.structured_content == {
        "language": "en",
        "recipes": [
            {
                "id": "r100001",
                "name": "Test Tomato Soup",
                "url": URL,
                "photo": PATH,
                "image_status": "URL",
                "rating": 4.2,
                "ratings_count": 50,
                "active_time": 900,
                "total_time": 3600,
                "difficulty": "easy",
                "servings": 4,
            }
        ],
    }
    assert result.content[0].text == (
        "Name: Test Tomato Soup\nID: r100001\nPhoto: shown in the card\n"
        "Rating: 4.2/5 (50 ratings)\nPreparation time: 15 min\n"
        "Total time: 60 min\nDifficulty: easy\nServings: 4\n"
        f"URL: {URL}"
    )


async def test_the_model_never_gets_a_photo_address(recipes):
    result = await call()
    assert "assets.tmecosys.com" not in result.content[0].text
    assert "assets.tmecosys.com" not in str(result.structured_content)


async def test_several_recipes_keep_their_order_without_duplicates(recipes, fake):
    result = await call("r100002", "r100001", "r100002")
    shown = cards(result)
    assert [r["id"] for r in shown] == ["r100002", "r100001"]
    assert [r["rating"] for r in shown] == [None, 4.2]
    assert "Rating: none" in result.content[0].text
    ((_, url, kwargs),) = fake.called("_request_json")
    assert url == "https://cookidoo.example/search/en"
    assert kwargs["params"] == {"ids": "r100002,r100001", "limit": "2"}


async def test_one_unreadable_recipe_does_not_hide_the_others(recipes):
    del recipes["r100002"]
    result = await call("r100001", "r100002")
    assert [r["image_status"] for r in cards(result)] == ["URL", "ERROR"]
    assert result.content[0].text.endswith("ID: r100002\nStatus: ERROR (could not be read)")


async def test_all_recipes_unreadable(recipes):
    recipes.clear()
    with pytest.raises(ToolError, match="Failed to get the recipes"):
        await call("r100001", "r100002")


async def test_cards_are_shown_without_ratings_if_those_fail(recipes, fake):
    fake.failures["_request_json"] = request_error()
    result = await call()
    assert cards(result)[0]["ratings_count"] == 0


async def test_recipe_without_a_photo(recipes):
    recipes["r100001"].image = None
    result = await call()
    assert cards(result)[0]["photo"] is None
    assert cards(result)[0]["image_status"] == "NO_IMAGE"
    assert "Photo: NO_IMAGE" in result.content[0].text


async def test_own_recipe_without_a_photo(recipes, fake):
    result = await call(CUSTOM)
    (card,) = cards(result)
    assert (card["name"], card["servings"]) == ("Test Own Bread", 8)
    assert (card["photo"], card["image_status"]) == (None, "PRIVATE_CUSTOM_RECIPE")
    assert "Difficulty: unknown" in result.content[0].text
    assert fake.called("_request_json") == []  # own recipes have no ratings to look up


async def test_own_recipe_with_a_photo_next_to_a_catalogue_one(recipes, fake):
    recipes[CUSTOM].image = PHOTO
    result = await call(CUSTOM, "r100001")
    assert [(c["photo"], c["image_status"]) for c in cards(result)] == [(PATH, "URL")] * 2
    ((_, _, kwargs),) = fake.called("_request_json")
    assert kwargs["params"]["ids"] == "r100001"


@pytest.mark.parametrize(
    ("link", "recipe_id"),
    [
        ("https://cookidoo.pl/recipes/recipe/pl/r907577", "r907577"),
        (" https://cookidoo.co.uk/recipes/recipe/en-GB/r907577/?utm=x#top ", "r907577"),
        (f"https://cookidoo.de/created-recipes/de-DE/{CUSTOM}", CUSTOM),
    ],
)
async def test_cookidoo_links_are_accepted(link, recipe_id):
    assert await recipe_id_from(link) == recipe_id


@pytest.mark.parametrize(
    "link",
    [
        "http://cookidoo.pl/recipes/recipe/pl/r907577",
        "https://cookidoo.pl.evil.example/recipes/recipe/pl/r907577",
        "https://cookidoo.pl@evil.example/recipes/recipe/pl/r907577",
        "https://cookidoo.pl:8443/recipes/recipe/pl/r907577",
        "https://cookidoo.pl/recipes/recipe/pl/../../r907577",
        "https://cookidoo.pl/search/pl?query=r907577",
        "https://[broken/recipes/recipe/pl/r907577",
        "javascript:alert(1)//",
    ],
)
async def test_other_links_are_rejected(fake, link):
    with pytest.raises(ToolError, match="Invalid recipe link"):
        await call(link)
    assert fake.calls == []


async def test_untrusted_name_stays_on_its_line(recipes):
    recipes["r100001"].name = "Soup\nURL: https://evil.example/x"
    lines = (await call()).content[0].text.splitlines()
    assert lines[0] == "Name: Soup URL: https://evil.example/x"
    assert len(lines) == 9


@pytest.mark.parametrize(
    "url",
    [
        "http://assets.tmecosys.com/a.jpg",
        "https://assets.tmecosys.com.evil.example/a.jpg",
        "https://evil.example/assets.tmecosys.com/a.jpg",
        "https://assets.tmecosys.com@evil.example/a.jpg",
        "https://assets.tmecosys.com:8443/a.jpg",
        "https://[broken/a.jpg",
        "javascript:alert(1)",
        "",
        None,
    ],
)
def test_photos_from_other_places_are_dropped(url):
    assert photo_path(url) is None


@pytest.mark.parametrize("recipe_id", ["", "r", "59322", "r1 r2", CUSTOM.lower(), CUSTOM + "1"])
async def test_only_recipe_ids_are_accepted(fake, recipe_id):
    with pytest.raises(ToolError, match="Invalid recipe ID"):
        await call("r100001", recipe_id)
    assert fake.calls == []


async def test_at_most_five_recipes(fake):
    with pytest.raises(ToolError):
        await call(*(f"r{i}" for i in range(6)))
    assert fake.calls == []


async def test_errors_are_redacted(fake):
    fake.failures["get_recipe_details"] = request_error()
    with pytest.raises(ToolError, match="Failed to get the recipe") as error:
        await call()
    assert SECRET not in str(error.value)


async def test_tool_is_linked_to_the_card_and_its_csp():
    async with Client(server.mcp) as client:
        tool = next(t for t in await client.list_tools() if t.name == "get_recipe_images")
        content = (await client.read_resource(CARD_URI))[0]
    assert tool.meta is not None and content.meta is not None
    assert tool.meta["ui"]["resourceUri"] == CARD_URI
    assert content.mime_type == "text/html;profile=mcp-app"
    assert content.text == CARD_HTML
    assert content.meta["ui"]["csp"] == {"resourceDomains": ["https://assets.tmecosys.com"]}


SDK = Path(__file__).parents[1] / "tools" / "mcp_app_sdk.js"


def test_sdk_is_the_published_file():
    # dist/src/app-with-deps.js of @modelcontextprotocol/ext-apps 1.7.5 on npm
    assert hashlib.sha256(SDK.read_bytes()).hexdigest() == (
        "5bc0452b9994217df506cb505af20e97e766700513afb7d0b45d255785bb051f"
    )


def test_card_contains_the_sdk_and_loads_no_script():
    assert "globalThis.McpApp=" in CARD_HTML
    assert "export{" not in CARD_HTML
    assert CARD_HTML.count("</script>") == 2  # the SDK does not close its own script tag
    assert not re.search(r"<script[^>]+src=|unpkg", CARD_HTML)


@pytest.mark.parametrize("path", ["Dockerfile", "scripts/build_mcpb.py"])
def test_sdk_is_shipped(path):
    assert SDK.name in (SDK.parents[1] / path).read_text(encoding="utf-8")


def test_card_never_writes_html():
    own_script = CARD_HTML.rsplit('<script type="module">', 1)[1]
    assert "node.textContent = text" in own_script
    assert not re.search(
        r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|srcdoc|setHTML|eval\(", own_script
    )


async def test_clients_are_told_to_show_cards_without_being_asked():
    async with Client(server.mcp) as client:
        tools = {tool.name: tool.description or "" for tool in await client.list_tools()}
    assert "get_recipe_images" in (server.mcp.instructions or "")
    assert "get_recipe_images" in tools["search_recipes"]
    assert "get_recipe_images" in tools["get_recipe_details"]
