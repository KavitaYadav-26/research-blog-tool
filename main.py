import os
import re
import time
from dotenv import load_dotenv
from openai import OpenAI
from urllib.parse import urlparse
from ddgs import DDGS
import trafilatura

load_dotenv()
client = OpenAI(
    base_url="https://api.xkiro.com/v1",
    api_key=os.getenv("XKIRO_API_KEY"),
    timeout=120,
)
MODEL = "cohere/command-a"


# xkiro ko sawaal bhejo. Fail ho to 5 baar dobara koshish karo.
def ask(prompt):
    for attempt in range(1, 6):
        try:
            print("xkiro ko bhej rahe hain, wait karo...")
            response = client.chat.completions.create(
                model=MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=4000,
            )
            return response.choices[0].message.content
        except Exception as e:
            print(f"Try {attempt} fail hua: {str(e)[:80]}")
            if attempt == 5:
                raise
            print("20 second ruk ke dobara try karenge...")
            time.sleep(20)


# Internet pe search karo. Fail ho to 3 baar try karo, phir khaali list do.
def search_web(query, max_results=6):
    for attempt in range(1, 4):
        try:
            return DDGS().text(query, max_results=max_results)
        except Exception as e:
            print(f"Search try {attempt} fail hua:", str(e)[:80])
            if attempt < 3:
                time.sleep(3)
    return []


# Kamzor sources (social media, forums) ko hatao.
BAD_DOMAINS = ("facebook.com", "instagram.com", "youtube.com", "pinterest.com",
               "quora.com", "reddit.com", "tiktok.com", "twitter.com", "x.com")


def good_result(r):
    host = urlparse(r["href"]).netloc.lower()
    return not any(host == d or host.endswith("." + d) for d in BAD_DOMAINS)


# Title me chipka hua kachra saaf karo.
def clean_title(title):
    return re.sub(r"\s+", " ", title).strip()[:90]


# Website ka poora text padho (NAYA). Fail ho to khaali text do.
def read_page(url, max_chars=4000):
    try:
        html = trafilatura.fetch_url(url)
        if not html:
            return ""
        text = trafilatura.extract(html)
        if not text:
            return ""
        return text[:max_chars]
    except Exception:
        return ""


# Model khud dekhe: topic "best list" wala hai ya koi ek specific cheez.
def detect_mode(topic):
    prompt = f"""Decide what kind of blog topic this is: "{topic}"

Answer LIST if the topic asks for the best or top items of a category, where many items can be compared.
Examples: best food in Delhi, top 10 laptops, best places to visit in Goa.

Answer SINGLE if the topic is about one specific thing, person, place, event, idea or question.
Examples: history of Taj Mahal, how to learn Python, what is blockchain.

Give only one word: LIST or SINGLE."""
    answer = ask(prompt).strip().upper()
    return "list" if answer.startswith("LIST") else "single"


# Model us topic ke hisaab se 2 search queries banaye.
def make_queries(topic, item):
    prompt = f"""Write 2 different web search queries to research "{item}" for a detailed blog (topic: "{topic}").
Each query should be 3 to 6 words, like a person typing in Google.
Give only the 2 queries, one per line, no numbers, no extra text."""
    lines = [l.strip(' -*"') for l in ask(prompt).splitlines() if l.strip()]
    if len(lines) >= 2:
        return lines[:2]
    return [item, f"{item} facts"]


# Web se pages padho (Stage 1-3 ke liye). Search fail ho to khaali text do.
def get_sources(queries, max_pages=6, max_chars=3000):
    results = []
    for q in queries:
        results += search_web(q, max_results=5)

    seen = set()
    unique = []
    for r in results:
        if r["href"] not in seen and good_result(r):
            seen.add(r["href"])
            unique.append(r)
    unique = unique[:max_pages]

    text = ""
    for i, r in enumerate(unique, 1):
        print(f"Page padh rahe hain [{i}]: {r['href']}")
        page = read_page(r["href"], max_chars=max_chars)
        content = page if page else r["body"]
        text += f"[{i}] {clean_title(r['title'])}\n{content}\n\n"
    return text


# Stage 1: web search karke 20 cheezon ki list
def find_items(topic):
    sources = get_sources([f"best {topic}", f"{topic} most famous top rated"])
    if sources:
        prompt = f"""Use ONLY the web sources below. List up to 20 of the best {topic}.
Put first the items that are recommended by many sources or recommended most strongly.
Give only the names, one per line, no numbers, no extra text.

SOURCES:
{sources}"""
    else:
        print("Search se kuch nahi mila, isliye list model ki yaadasht se hai.")
        prompt = f"List 20 of the best {topic}. Give only the names, one per line, no numbers, no extra text."
    return ask(prompt), sources


# Stage 2: 20 mein se 5
def filter_items(topic, items, sources):
    src_block = f"\nWeb sources:\n{sources}\n" if sources else ""
    prompt = f"""Here is a list for the topic "{topic}":

{items}
{src_block}
Pick the 5 best items from this list.
If web sources are given, prefer the items that the sources recommend most.
Remove weak items, duplicates, and anything that does not truly belong to the topic.
Give only the 5 names, one per line, no numbers, no extra text."""
    return ask(prompt)


# Stage 3: 5 mein se 1
def pick_best(topic, items, sources):
    src_block = f"\nWeb sources:\n{sources}\n" if sources else ""
    prompt = f"""Here are the top items for the topic "{topic}":

{items}
{src_block}
Pick the ONE item that is truly the best for this topic.
If web sources are given, pick the one that the sources recommend most often and most strongly.
Do not choose based on how interesting its story is or how much information is available about it.
Give only the name of that one item, nothing else."""
    return ask(prompt).strip().split("\n")[0].strip(' *"-')


# Stage 4: search karke, websites ka poora text padhke research
def research_item(topic, item):
    queries = make_queries(topic, item)
    results = search_web(queries[0], max_results=6)
    results += search_web(queries[1], max_results=4)

    # Ek hi link do baar na aaye, kamzor sources hatao
    seen = set()
    unique = []
    for r in results:
        if r["href"] not in seen and good_result(r):
            seen.add(r["href"])
            unique.append(r)
    results = unique[:5]

    if not results:
        raise SystemExit("Search se koi source nahi mila. Bina sources ke blog nahi likhenge. Dobara try karo.")

    sources_text = ""
    sources_list = ""
    for i, r in enumerate(results, 1):
        print(f"Page padh rahe hain [{i}]: {r['href']}")
        page = read_page(r["href"])
        content = page if page else r["body"]
        title = clean_title(r["title"])
        sources_text += f"[{i}] {title}\n{r['href']}\n{content}\n\n"
        sources_list += f"[{i}] {title} - {r['href']}\n"

    prompt = f"""Write a detailed research summary about "{item}" (topic: "{topic}").

Use ONLY the web sources below. After each fact, add the source number like [1] or [2].
If sources disagree (different places, dates, names or numbers), write each version with its source number and say clearly that they disagree.
Keep different time periods separate and clear. Do not connect facts that the sources do not connect.
Only write about this exact item. Do not guess. Do not add opinions unless a source says them.
If something is not in the sources, do not include it.
Do not add any name, date, or number that is not in the sources.

SOURCES:
{sources_text}"""
    return ask(prompt), sources_list


# Stage 5: SEO blog
def write_blog(topic, item, research, words):
    prompt = f"""Write an SEO-friendly blog post about "{item}" (topic: "{topic}").

Use ONLY the facts in the research below. Do not add new dates, names, places, ingredients, menu items or claims.
If the research says sources disagree, or gives different places, dates or numbers, write both versions and clearly say that sources differ. Do not pick one silently.
Keep different time periods separate. Do not mix them into one story.
Do not call anything "best" or give opinions unless the research says so.
Do not use source numbers like [1] inside the blog text.
Do not write a Sources section. It will be added later.

RESEARCH:
{research}

Format the output exactly like this:
Title: (under 60 characters)
Meta description: (under 155 characters)
URL slug: (lowercase words joined by hyphens)

Then the blog in Markdown:
- one H1 heading
- several H2 and H3 headings
- about {words} words
- short paragraphs and an engaging introduction
- a FAQ section with 4 questions
- a conclusion
Use natural keywords related to the topic. Write in simple, clear English.
Do not use bold (**) anywhere in the output. The Title, Meta description and URL slug lines must be plain text, and headings must be plain text without ** around them."""
    return ask(prompt)


# Blog ka final safai: bold hatao, Sources khud jodo (model ke bharose nahi)
def finish_blog(blog, sources_list):
    blog = blog.replace("**", "").rstrip()
    lines = "\n".join("- " + l for l in sources_list.strip().splitlines())
    return blog + "\n\n## Sources\n\n" + lines + "\n"


# ---------- Web app (Django) ke liye ----------

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "outputs")


class BlogError(Exception):
    pass


# Poora pipeline chalao. progress(msg) har stage par call hota hai.
def generate_blog(topic, length="short", progress=print):
    topic = topic.strip()
    words = "1200" if length == "long" else "600"
    try:
        progress("Understanding the topic")
        mode = detect_mode(topic)

        if mode == "list":
            progress("Searching the web for the best items")
            items, sources = find_items(topic)
            progress("Narrowing down to the top 5")
            best5 = filter_items(topic, items, sources)
            progress("Picking the best one")
            best = pick_best(topic, best5, sources)
        else:
            best = topic

        progress(f"Researching: {best}")
        research, sources_list = research_item(topic, best)

        progress("Writing the blog")
        blog = write_blog(topic, best, research, words)
        blog = finish_blog(blog, sources_list)
    except SystemExit as e:
        raise BlogError(str(e)) from None

    safe_name = re.sub(r"[^a-z0-9]+", "-", best.strip().lower()).strip("-") or "blog"
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(os.path.join(OUTPUT_DIR, f"{safe_name}.md"), "w", encoding="utf-8") as f:
        f.write(blog)
    return {"blog": blog, "item": best, "mode": mode, "file": f"{safe_name}.md"}


# ---------- Yahan se program chalta hai ----------
if __name__ == "__main__":

    topic = input("Topic daalo: ")
    mode = detect_mode(topic)
    print("Topic type:", mode)

    if mode == "list":
        items, sources = find_items(topic)
        print(items)

        best5 = filter_items(topic, items, sources)
        print("--- Top 5 ---")
        print(best5)

        best = pick_best(topic, best5, sources)
        print("--- Best ---")
        print(best)
    else:
        best = topic.strip()

    research, sources_list = research_item(topic, best)
    print("--- Research ---")
    print(research)
    print("\nSOURCES:\n" + sources_list)

    length = input("Blog kitna lamba chahiye? short ya long: ")
    words = "1200" if length.strip().lower() == "long" else "600"
    blog = write_blog(topic, best, research, words)
    blog = finish_blog(blog, sources_list)
    print("--- Blog ---")
    print(blog)

    safe_name = re.sub(r"[^a-z0-9]+", "-", best.strip().lower()).strip("-") or "blog"
    os.makedirs("outputs", exist_ok=True)
    path = f"outputs/{safe_name}.md"
    with open(path, "w", encoding="utf-8") as f:
        f.write(blog)
    print("Blog save ho gaya:", path)