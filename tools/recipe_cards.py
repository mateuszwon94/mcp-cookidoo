"""Recipe photo cards: a tool with the data and a ui:// resource (MCP App) that draws it."""

import asyncio
import re
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from cookidoo_api.helpers import get_localization_options
from fastmcp import FastMCP
from fastmcp.apps import AppConfig, ResourceCSP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from pydantic import Field

from security import tool_error
from tools.common import READ_ONLY, one_line, service, tool

CARD_URI = "ui://cookidoo/recipe-card.html"
IMAGE_HOST = "assets.tmecosys.com"
MAX_CARDS = 5

_CATALOGUE_ID = re.compile(r"r[0-9]{1,30}")
_CUSTOM_ID = re.compile(r"[0-9A-Z]{26}")
_RECIPE_PATH = re.compile(r"/(?:recipes/recipe|created-recipes)/[A-Za-z-]{2,10}/([0-9A-Za-z]+)/?")

# URL: the card has a photo. PRIVATE_CUSTOM_RECIPE: the user's own recipe, without a photo that
# can be shown. NO_IMAGE: a catalogue recipe without one. ERROR: the recipe could not be read.
ImageStatus = Literal["URL", "PRIVATE_CUSTOM_RECIPE", "NO_IMAGE", "ERROR"]


def _sdk() -> str:
    """
    The MCP Apps SDK as a script that sets globalThis.McpApp.

    mcp_app_sdk.js is dist/src/app-with-deps.js of @modelcontextprotocol/ext-apps 1.7.5,
    unmodified (see NOTICE). It is part of the page so that the card needs no CDN; an inline
    script cannot be imported from, so its export list is replaced by an assignment.
    """
    source = Path(__file__).with_name("mcp_app_sdk.js").read_text(encoding="utf-8")
    code, exports = source.rsplit("export{", 1)
    match = re.search(r"(?:^|,)([\w$]+) as App(?=[,}])", exports)
    if match is None:
        raise RuntimeError("mcp_app_sdk.js does not export App")
    return f"{code}globalThis.McpApp={match[1]};"


# Names come from Cookidoo and are untrusted: the script only ever sets them as textContent or
# alt text, never as HTML, opens only https addresses and loads photos only from IMAGE_HOST.
CARD_HTML = """\
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Cookidoo</title>
<style>
  body { margin: 0; padding: 4px 8px; font: 16px/1.5 system-ui, sans-serif;
         background: transparent; }
  article { max-width: 520px; margin: 0 0 28px; }
  article:last-child { margin-bottom: 4px; }
  h2 { margin: 0 0 10px; font-size: 1.2rem; line-height: 1.3; overflow-wrap: anywhere; }
  h2 a { color: inherit; text-underline-offset: 3px; }
  img { display: block; width: 100%; aspect-ratio: 584 / 480; object-fit: cover;
        border-radius: 14px; background: #8882; }
  .note { margin: 0; padding: 28px 16px; border-radius: 14px; background: #8882;
          text-align: center; opacity: .75; }
  ul { margin: 10px 0 0; padding-left: 24px; }
  li { margin: 2px 0; }
</style>
</head>
<body>
<main id="recipes"></main>
<script type="module">__SDK__</script>
<script type="module">
  const App = globalThis.McpApp;

  const TEXTS = {
    en: {
      rating: "Rating", active: "Preparation time", total: "Total time",
      difficulty: "Difficulty", servings: "Servings", h: "h", min: "min",
      easy: "easy", medium: "medium", advanced: "advanced",
      noPhoto: "No photo", ownNoPhoto: "Your own recipe, no photo",
      failed: "This recipe could not be loaded",
      ratings: { one: "rating", other: "ratings" },
    },
    pl: {
      rating: "Ocena", active: "Czas przygotowania", total: "Czas całkowity",
      difficulty: "Stopień trudności", servings: "Liczba porcji", h: "godz.", min: "min",
      easy: "łatwy", medium: "średni", advanced: "zaawansowany",
      noPhoto: "Brak zdjęcia", ownNoPhoto: "Własny przepis, bez zdjęcia",
      failed: "Nie udało się wczytać tego przepisu",
      ratings: { one: "ocena", few: "oceny", many: "ocen", other: "oceny" },
    },
  };
  const app = new App({ name: "Cookidoo recipe cards", version: "1.0.0" });

  const element = (tag, text) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
  };

  const safeUrl = (value, base) => {
    try {
      const url = new URL(value, base);
      return url.protocol === "https:" && (!base || url.origin === base) ? url.href : null;
    } catch {
      return null;
    }
  };

  const duration = (seconds, texts) => {
    const minutes = Math.round(seconds / 60);
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    const parts = [hours && `${hours} ${texts.h}`, (rest || !hours) && `${rest} ${texts.min}`];
    return parts.filter(Boolean).join(" ");
  };

  const rating = (recipe, language, texts) => {
    const full = Math.max(0, Math.min(5, Math.round(recipe.rating)));
    const value = recipe.rating.toLocaleString(language, { maximumFractionDigits: 1 });
    const count = recipe.ratings_count;
    const noun = texts.ratings[new Intl.PluralRules(language).select(count)] ?? texts.ratings.other;
    return `${"★".repeat(full)}${"☆".repeat(5 - full)} ${value}/5 (${count} ${noun})`;
  };

  const card = (recipe, language, texts) => {
    const article = element("article");
    const title = element("h2");
    const url = safeUrl(recipe.url);
    if (url) {
      const link = element("a", recipe.name);
      link.href = url;
      // The sandbox may block new windows: ask the host to open the recipe.
      link.onclick = (event) => {
        event.preventDefault();
        app.openLink({ url });
      };
      title.append(link);
    } else {
      title.textContent = recipe.name;
    }
    article.append(title);

    const note = (text) => {
      const box = element("p", text);
      box.className = "note";
      return box;
    };
    if (recipe.image_status === "ERROR") {
      article.append(note(texts.failed));
      return article;
    }
    const photo = recipe.photo && safeUrl(recipe.photo, "https://__IMAGE_HOST__");
    if (photo) {
      const image = element("img");
      image.alt = recipe.name;
      image.onerror = () => image.replaceWith(note(texts.noPhoto));
      image.src = photo;
      article.append(image);
    } else {
      const own = recipe.image_status === "PRIVATE_CUSTOM_RECIPE";
      article.append(note(own ? texts.ownNoPhoto : texts.noPhoto));
    }

    const facts = element("ul");
    const fact = (label, value) => {
      const item = element("li");
      item.append(element("strong", `${label}:`), ` ${value}`);
      facts.append(item);
    };
    if (recipe.ratings_count) fact(texts.rating, rating(recipe, language, texts));
    if (recipe.active_time) fact(texts.active, duration(recipe.active_time, texts));
    if (recipe.total_time) fact(texts.total, duration(recipe.total_time, texts));
    if (recipe.difficulty) {
      const level = Object.hasOwn(texts, recipe.difficulty) && texts[recipe.difficulty];
      fact(texts.difficulty, level || recipe.difficulty);
    }
    if (recipe.servings) fact(texts.servings, recipe.servings);
    article.append(facts);
    return article;
  };

  // Set before connect(), so that the first result is not missed.
  app.ontoolresult = ({ structuredContent: data }) => {
    if (!data?.recipes) return;
    const language = Object.hasOwn(TEXTS, data.language) ? data.language : "en";
    document.documentElement.lang = language;
    document.getElementById("recipes").replaceChildren(
      ...data.recipes.map((recipe) => card(recipe, language, TEXTS[language])),
    );
  };

  await app.connect();
</script>
</body>
</html>
""".replace("__IMAGE_HOST__", IMAGE_HOST).replace("__SDK__", _sdk())


def photo_path(url: str | None) -> str | None:
    """
    The photo's path if it is on Cookidoo's image host, else None.

    Only the card gets to know the full address: a model that sees one tends to repeat the photo
    as a Markdown image, which Claude shows as an empty box.
    """
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc != IMAGE_HOST:
        return None
    return parts.path + (f"?{parts.query}" if parts.query else "")


async def recipe_id_from(value: str) -> str:
    """
    The recipe ID in an ID or a Cookidoo recipe link.

    Links are only read, never opened: the ID is looked up on the account's own Cookidoo site.
    """
    value = value.strip()
    if "/" in value:
        try:
            parts = urlsplit(value)
        except ValueError:
            parts = urlsplit("")
        hosts = {urlsplit(option.url).netloc for option in await get_localization_options()}
        match = _RECIPE_PATH.fullmatch(parts.path)
        if parts.scheme != "https" or parts.netloc not in hosts or match is None:
            raise ToolError("Invalid recipe link: expected an https link to a Cookidoo recipe.")
        value = match[1]
    if not (_CATALOGUE_ID.fullmatch(value) or _CUSTOM_ID.fullmatch(value)):
        raise ToolError(
            "Invalid recipe ID: expected 'r' and digits (e.g. 'r59322') or a custom recipe ID."
        )
    return value


def _minutes(seconds: int | None) -> str:
    return f"{round(seconds / 60)} min" if seconds else "unknown"


def _text(card: dict[str, Any]) -> str:
    """The card as text, for the model and for clients that cannot draw it."""
    if card["image_status"] == "ERROR":
        return f"ID: {card['id']}\nStatus: ERROR (could not be read)"
    rating = (
        f"{card['rating']}/5 ({card['ratings_count']} ratings)" if card["ratings_count"] else "none"
    )
    return "\n".join(
        [
            f"Name: {card['name']}",
            f"ID: {card['id']}",
            f"Photo: {card['image_status'] if card['photo'] is None else 'shown in the card'}",
            f"Rating: {rating}",
            f"Preparation time: {_minutes(card['active_time'])}",
            f"Total time: {_minutes(card['total_time'])}",
            f"Difficulty: {card['difficulty'] or 'unknown'}",
            f"Servings: {card['servings'] or 'unknown'}",
            f"URL: {card['url']}",
        ]
    )


async def _load(recipe_id: str) -> dict[str, Any]:
    """A recipe's card data, without its rating."""
    if custom := _CUSTOM_ID.fullmatch(recipe_id) is not None:
        recipe, _ = await service().get_custom_recipe(recipe_id)
    else:
        recipe = await service().get_recipe_details(recipe_id)
    photo = photo_path(recipe.image)
    missing: ImageStatus = "PRIVATE_CUSTOM_RECIPE" if custom else "NO_IMAGE"
    return {
        "id": recipe.id,
        "name": one_line(recipe.name),
        "url": recipe.url,
        "photo": photo,
        "image_status": "URL" if photo else missing,
        "rating": None,
        "ratings_count": 0,
        "active_time": recipe.active_time,
        "total_time": recipe.total_time,
        "difficulty": one_line(getattr(recipe, "difficulty", None)),
        "servings": recipe.serving_size,
    }


async def _ratings(ids: list[str]) -> dict[str, tuple[float, int]]:
    """Ratings of the catalogue recipes: a separate search, and no reason to fail the cards."""
    catalogue = [recipe_id for recipe_id in ids if _CATALOGUE_ID.fullmatch(recipe_id)]
    if not catalogue:
        return {}
    try:
        return await service().get_ratings(catalogue)
    except Exception:
        return {}


@tool(READ_ONLY, app=AppConfig(resource_uri=CARD_URI))
async def get_recipe_images(
    recipe_ids: Annotated[list[str], Field(min_length=1, max_length=MAX_CARDS)],
) -> ToolResult:
    """
    Show Cookidoo recipes to the user as cards with their photos.

    This is the standard way to present recipes: use it every time you suggest, compare or
    describe them, even if the user did not mention photos. Skip it only when no recipe is being
    presented (e.g. adding a known one to the shopping list) or its card is already shown.

    Each card has the linked name, photo, rating, preparation and total time, difficulty and
    servings. The cards appear in the conversation at the point of this call and are the main
    part of the answer: choose the recipes first, then call this once with all of them. After
    it, do not list the recipes or these facts again: add only what the cards lack, briefly.
    The photos exist only in the cards, so never write a Markdown image for them.

    Args:
        recipe_ids: 1 to 5 recipes in display order, catalogue or the user's own: IDs
            (e.g. ["r59322"]) or https links to them on Cookidoo
    """
    ids = list(dict.fromkeys([await recipe_id_from(value) for value in recipe_ids]))
    ratings, loaded = await asyncio.gather(
        _ratings(ids),
        asyncio.gather(*(_load(recipe_id) for recipe_id in ids), return_exceptions=True),
    )

    cards: list[dict[str, Any]] = []
    errors: list[Exception] = []
    for recipe_id, card in zip(ids, loaded, strict=True):
        if isinstance(card, dict):
            if recipe_id in ratings:
                card["rating"], card["ratings_count"] = ratings[recipe_id]
            cards.append(card)
        elif isinstance(card, Exception):
            errors.append(card)
            cards.append({"id": recipe_id, "name": recipe_id, "image_status": "ERROR"})
        else:
            raise card
    if len(errors) == len(ids):
        raise tool_error("Failed to get the recipes", errors[0]) from errors[0]

    return ToolResult(
        content="\n\n".join(map(_text, cards)),
        structured_content={
            "language": service().settings.language.split("-")[0].lower(),
            "recipes": cards,
        },
    )


def register_card(mcp: FastMCP) -> None:
    """Register the card's HTML. Its sandbox may load nothing but the photos."""
    mcp.resource(
        CARD_URI,
        name="Recipe cards",
        description="Cards with recipe photos and key facts, drawn for get_recipe_images",
        app=AppConfig(csp=ResourceCSP(resource_domains=[f"https://{IMAGE_HOST}"])),
    )(lambda: CARD_HTML)
