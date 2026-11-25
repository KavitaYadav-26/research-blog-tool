"""All prompt and search-query templates live in this one file.

The stages only fill in the variables. To change wording or queries, change it here.
Query templates use {placeholders} that the stages fill with str.format().
"""
from blogs.pipeline import languages as _lang  # noqa: E402


LIST_DISCOVERY_QUERIES = ("{topic}", "{subject} most famous recommended")
PERIOD_DISCOVERY_QUERIES = LIST_DISCOVERY_QUERIES + (
    "{subject} oldest earliest origin before {cutoff} CE",
)
DATING_QUERIES = ("{item} origin date history", "{item} archaeological evidence dating")


def topic_prompt(topic, default_count):
    return f"""You are a research editor. Analyse this blog topic: "{topic}"

Return ONLY a JSON object with exactly these keys:
- "subject": the main subject, short and exact
- "mode": "list" if the topic asks for the best or top items of a category (examples: best food in Delhi, top 10 laptops, which laptop should I buy), otherwise "single" (examples: history of Taj Mahal, what is blockchain)
- "list_type": only for mode "list".
    "roundup" if the reader wants several items covered (examples: top 10 laptops, best food in Delhi).
    "pick_one" if the reader wants one recommendation (examples: which laptop should I buy, best laptop for a student).
    Use "not applicable" when mode is "single".
- "item_count": integer. For "roundup": the number in the topic if there is one (top 10 means 10), otherwise {default_count}. For "pick_one": 1. For "single": 0.
- "scope": one sentence on what the blog should cover and what it should not
- "time_period": for example "1600-1700", "20th century", "present day", or "not applicable"
- "geography": country or region, or "not applicable"
- "is_historical": true if the topic depends on history, origin or chronology, otherwise false
- "ancient_only": true only if the topic itself uses the word "ancient" to restrict its items, otherwise false
- "objective": one sentence on what the reader should learn

Do not add facts that the topic does not imply."""


def period_rule(time_period, geography):
    return f"Time period: {time_period}. Geography: {geography}.\n"


def task_pick_one():
    return (
        "Pick the ONE best item for this topic. Choose the item that the sources "
        "recommend most often and most strongly. Do not choose by how interesting "
        "its story is or how much information exists about it."
    )


def task_roundup(limit):
    return (
        f"Pick the {limit} best items for this topic. "
        "Put first the items that many sources recommend."
    )


def task_period_candidates(limit):
    return (
        f"List {limit} candidate items for this topic. Include items that the sources "
        "describe as ancient or very old, even if you doubt their exact dates, because "
        "dates will be verified in a later step. Put first the items that many sources mention."
    )


def task_early_candidates(limit, cutoff):
    return (
        f"List up to {limit} candidate items for this topic that the sources describe "
        f"as dating from before {cutoff} CE, or as among the earliest examples. "
        "Dates will be verified in a later step, so include an item if a source "
        "suggests it may be that early."
    )


def discovery_prompt(topic, scope, task, period, exclude, sources_text):
    exclude_rule = ""
    if exclude:
        exclude_rule = (
            "Do not include any of these items, they were already checked: "
            + "; ".join(exclude) + "\n"
        )
    return f"""Topic: "{topic}"
Scope: {scope}

Use ONLY the web sources below. {task}
Only include items that truly belong to the topic and scope. No duplicates.
{period}{exclude_rule}Every item must be the same kind of thing the topic names. Do not mix different kinds of things.
Use one clear name per item, not a group. If an item belongs to one specific place, write the place after a comma (Name, Place).
Do not include any item that the sources do not mention.

Return ONLY JSON in this shape: {{"items": ["name 1", "name 2"]}}

SOURCES:
{sources_text}"""


def queries_prompt(topic, subject, geography, cutoff, count, used, examined):
    return f"""I am researching this blog topic: "{topic}" (subject: {subject}, geography: {geography}).
I need items that date from before {cutoff} CE, so I need web searches that find the EARLIEST examples, not the most famous ones.

Write {count} different web search queries (3 to 8 words each) that would find such early items. Use period, dynasty or culture names that are relevant to this subject and place.
Do not repeat these earlier queries: {"; ".join(used) or "none"}
These items were already checked, so aim at different items: {"; ".join(examined) or "none"}

Return ONLY JSON in this shape: {{"queries": ["query 1", "query 2"]}}"""


def dating_prompt(item, topic, subject, sources_text):
    return f"""Item: "{item}"
Blog topic: "{topic}"
Topic subject: "{subject}"

Use ONLY the web sources below. Do not use your own knowledge.
Find what the sources say about WHEN this item originated.

Rules:
- Report a date only if a source states it for this exact item.
- If a source says that scholars or sources disagree on the date, report each date as a separate claim from that source.
- "kind": "structure" if the date is for the existing structure, or for an origin supported by archaeology or inscriptions. "tradition" if it is only a legend, belief or claim without evidence (example: "believed to be 5000 years old").
- Convert every date to integer years: year_from and year_to. CE is positive, BCE is negative. "5th century CE" = 401 to 500. "c. 450 CE" = 440 to 460. "8th century" = 701 to 800.
- "evidence": one short sentence in your own words. No quotes.
- "fits_topic": false only if the sources show this item is not the kind of thing the topic subject is about. Otherwise true. Give a short "fits_reason".

Return ONLY JSON in this shape:
{{"fits_topic": true, "fits_reason": "...", "claims": [{{"source": 1, "kind": "structure", "date_text": "5th century CE", "year_from": 401, "year_to": 500, "evidence": "..."}}]}}

SOURCES:
{sources_text}"""


def plan_prompt(topic, subject, scope, objective, is_historical, time_period,
                max_aspects, queries_per_aspect, placeholder):
    if is_historical:
        history_rule = (
            "The topic depends on history, so include aspects for origin, chronology, "
            "important people or events, and how it developed up to today."
        )
    else:
        history_rule = "The topic is not mainly historical, so keep history to at most one short aspect."
    return f"""You are planning research for a detailed, fact-checked blog.
Blog topic: "{topic}"
Subject: {subject}
Scope: {scope}
Reader objective: {objective}
Time period: {time_period}

Each item in the blog will be researched separately, using the same list of aspects. Decide yourself how many aspects this topic really needs: as many as it takes to cover it well for the reader objective, and no more. A small topic may need only a few; a big topic may need many. Each aspect becomes one section of the blog, so every aspect must add something new and no two may overlap. Do not pad the list and do not cut useful aspects. Never write more than {max_aspects} (a safety limit, not a target).
{history_rule}

For each aspect give:
- "key": a short lowercase name using letters and underscores
- "question": one clear research question about "{placeholder}"
- "queries": {queries_per_aspect} web search queries (3 to 8 words each). Every query must contain {placeholder} exactly, which stands for the item name.

Do not state any fact. Only plan what to look for.

Return ONLY JSON in this shape:
{{"aspects": [{{"key": "origin", "question": "...", "queries": ["{placeholder} ..."]}}]}}"""


def research_prompt(item, question, topic, sources_text, max_facts):
    return f"""Blog topic: "{topic}"
Item: "{item}"
Research question: {question}

Use ONLY the web sources below. Do not use your own knowledge.
Extract the facts that answer the research question about this exact item.

Rules:
- Write each fact as one short statement in your own words. No quotes. Do not copy sentences.
- One fact per statement. At most {max_facts} facts. Skip anything that is not about this item.
- "sources": list the number of EVERY source that states that fact. Only list a source that really states it.
- Keep names, dates and numbers exactly as the source gives them. Do not add any name, date or number that is not in the sources.
- If sources disagree on something (a date, a name, a number, a place), do NOT put it in "facts". Put it in "conflicts" with each version and its sources.
- "date_text": the date or period the fact is about, as written in the sources, or "" if none.

Return ONLY JSON in this shape:
{{"facts": [{{"statement": "...", "sources": [1, 2], "date_text": ""}}], "conflicts": [{{"topic": "what they disagree about", "versions": [{{"statement": "...", "sources": [1]}}, {{"statement": "...", "sources": [2]}}]}}]}}

SOURCES:
{sources_text}"""


def followup_queries_prompt(item, question, used, count):
    return f"""I am researching "{item}". Research question: {question}
These searches did not give enough well-supported facts: {"; ".join(used)}

Write {count} different web search queries (3 to 8 words each) that could find more reliable sources, such as encyclopedia, government, university or museum pages. Each query must contain the item name.
Do not state any fact.

Return ONLY JSON in this shape: {{"queries": ["query 1", "query 2"]}}"""


def corroboration_prompt(item, statement, sources_text):
    return f"""Statement about "{item}": "{statement}"

Use ONLY the web sources below. Which sources clearly state this same fact? The meaning must match, and so must the names, dates and numbers. A source that only mentions the topic, or says something different, does not count.

Return ONLY JSON in this shape (an empty list if no source states it): {{"sources": [1, 3]}}

SOURCES:
{sources_text}"""


def outline_prompt(topic, subject, scope, objective, mode, list_type, facts_text, max_sections, language="en"):
    if mode == "list" and list_type == "roundup":
        structure = (
            "This is a roundup. Write exactly one section per item, in the order the items are given "
            "(the first item is the best). Each heading must contain the item name."
        )
    elif mode == "list":
        structure = "This blog recommends one item. Sections follow a clear order: why it is the pick, then its details."
    else:
        structure = "Order the sections so the reader moves from the basics to the details."
    return f"""You are planning the outline of a fact-checked blog.
Blog topic: "{topic}"
Subject: {subject}
Scope: {scope}
Reader objective: {objective}

Below are the ONLY facts you may use. Each fact has an id in square brackets.
{structure}
At most {max_sections} sections.

Rules:
- A section lists the ids of the facts it will use. Use only ids that appear below.
- Use each fact id in at most one section.
- Every section must cover a different aspect. Never make two sections that explain the same thing.
- Do not add any fact, name, date or number that is not in the list.
- "title": under 60 characters, clear and useful for search.
- "meta_description": under 155 characters.
- "intro_points" and "conclusion_points": one sentence each saying what that part covers. No new facts.{_lang.rule(language, outline=True)}

Return ONLY JSON in this shape:
{{"title": "...", "meta_description": "...", "intro_points": "...", "sections": [{{"heading": "...", "item": "item name or empty", "claim_ids": [12, 15]}}], "conclusion_points": "..."}}

FACTS:
{facts_text}"""


# Words and phrases that make a blog sound like filler. The writer is told to avoid them,
# and fact_check reports any that still appear.
STYLE_BANNED = [
    "vibrant", "immense", "tapestry", "deeply", "delve", "testament", "cornerstone", "multifaceted",
    "cherished", "transformative", "rich cultural heritage", "this blog explores", "holds immense",
    "holds a special place", "it is a time of", "in conclusion", "ever-evolving", "in today's world",
]


def write_section_prompt(topic, kind, heading, points, facts_text, words, other_headings=(), language="en"):
    lname = "English" if _lang.is_english(language) else _lang.info(language)["name"]
    if kind == "section":
        others = "; ".join(h for h in other_headings if h != heading)
        avoid = f"\n- Other sections of this blog cover: {others}. Do not repeat what they cover." if others else ""
        banned = ", ".join(f'"{w}"' for w in STYLE_BANNED)
        body = f"""Write the section "{heading}" of the blog. About {words} words.

Use ONLY the facts below. Each fact has an id.
- Write natural, clear paragraphs in simple {lname}. Do not copy wording from the facts.
- End EVERY paragraph with the ids of the facts used in it, in this exact form: [[c12,c15]]
- Do not add any name, date, number, place or claim that is not in the facts.
- Stories, legends and religious beliefs must be told as belief, for example "according to tradition" or "the legend says". Never state them as plain historical fact.
- Do not define the subject again unless the heading is a definition. Go straight to what this section is about.
- Never use these words or phrases: {banned}. Say things plainly instead.
- Do not use numbered lists. Do not write a heading. Do not say "the facts" or "the sources".{avoid}{_lang.rule(language)}

FACTS:
{facts_text}"""
    else:
        part = "introduction" if kind == "intro" else "conclusion"
        banned = ", ".join(f'"{w}"' for w in STYLE_BANNED)
        body = f"""Write the {part} of the blog. About {words} words.

What it should cover: {points}
- You have no facts for this part. Do not state any fact: no places, communities, history, beliefs, names, dates or numbers.
- Only tell the reader what this blog will cover (or, for a conclusion, remind them of what it covered) and invite them to read on.
- Never use these words or phrases: {banned}.
- Write in simple, clear {lname}. Do not write a heading. Do not use [[ ]] markers.{_lang.rule(language)}"""
    return f"""You are writing one part of a fact-checked blog.
Blog topic: "{topic}"
{body}"""





# Shared style for all images in one blog
IMAGE_STYLE = (
    "high quality, natural colours, soft light, sharp detail, wide landscape composition, "
    "no text, no letters, no watermark, no logo"
)


def image_plan_prompt(title, subject, sections_text, max_images):
    return f"""You are a professional blog art director.

Read the blog title, subject and sections carefully.
Plan up to {max_images} different AI-generated images: one hero picture plus one picture for EVERY section below.

Blog title: "{title}"
Subject: {subject}

Rules:
- Give every section its own picture. Only skip a section if it truly cannot be shown visually.
- The first image must be the main blog cover with "section": "hero".
- Other images must visually explain different blog sections.
- Use the exact section heading for each image's "section".
- Create at most one image per section.
- Every image must show a different scene. Never repeat the same visual.
- Images must directly match the blog content. Do not invent events, places, objects or details.
- Describe the actual scene in detail: subject, setting, background, activity, composition, camera angle, lighting and mood.
- Write each image prompt in 3-5 descriptive English sentences.
- Use a landscape 16:9 composition suitable for blog articles.
- The blog can be about ANY topic (food, tech, travel, health, business, history, culture...). Pick ONE visual style that suits this topic (for example realistic photo style for food, travel, products and tech; illustration for history, ideas and abstract topics) and use that same style in every prompt so the pictures look like one set.
- Make each scene concrete and specific to its section: real objects, places, tools and situations from the text, not generic stock scenes.
- Only if the topic is religious, historical or cultural: stay accurate and respectful. Show places, objects, symbols and crowds from a distance. Never draw a god, deity or holy figure as a person; show a symbol or the place instead.
- No real or named people and no close-up faces. Show people only in general terms.
- No text, letters, captions, watermark or logo inside images.
- Write one accurate alt text under 120 characters for each image.

Return ONLY valid JSON in this format:
{{"images": [
    {{"section": "hero", "prompt": "Detailed hero image scene...", "alt": "Description of the image."}},
    {{"section": "Exact section heading", "prompt": "A different detailed scene...", "alt": "Description of the image."}}
]}}

BLOG SECTIONS:
{sections_text}"""


def video_scene_prompt(topic, kind, heading, points, facts_text, words, language="en"):
    if kind == "intro":
        job = f"Write the opening of the video: a short hook, then say what the video covers. Cover this: {points}"
    elif kind == "outro":
        job = f"Write the closing of the video: sum up what the viewer learned and end calmly. Cover this: {points}"
    else:
        job = f'Narrate the section "{heading}" using ONLY the facts below.'
    facts = f"\n\nFACTS (the only things you may state):\n{facts_text}" if facts_text else ""
    return f"""You write the spoken narration for ONE scene of a short explainer video about "{topic}".
{job}

Rules:
- About {words} words. It will be read aloud by a voice, so write the way people speak: short sentences, plain words.
- Plain text only: no headings, no bullet points, no markdown, no emojis, no stage directions, no "Scene 1".
- Do not add any fact, name, date or number that is not in the facts. {"Do not state any fact at all in this part." if not facts_text else ""}
- Do not say "in this section" or "as mentioned above". Do not greet the viewer twice.
- Write numbers so a voice can read them naturally.{_lang.rule(language)}{facts}"""