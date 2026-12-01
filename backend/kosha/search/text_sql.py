"""The parts of an item's text that come from its media and links, as SQL
fragments shared by everything that reads an item: the search columns
(search/index.py), embeddings (search/embeddings.py), Jev (jev.py) and the
pipeline's `show`. Each is a scalar subquery correlated on `{item}.id`.

The "gist" of a media file is what it is about in a few sentences: its
summary when it has one, else its description, else the start of its transcript.
"""
GIST_MAX_CHARS = 600  # of one media file's gist; a summary is shorter, this cuts a bare transcript

GIST = f"left(coalesce(m.extract_summary, m.extract_text), {GIST_MAX_CHARS})"


def media_gists(item: str = "i") -> str:
    """Alt text and gist of every media file, one line each."""
    return (f"(SELECT string_agg(concat_ws(' ', m.alt_text, {GIST}), E'\\n' ORDER BY m.position) FROM item_media m "
            f"WHERE m.item_id = {item}.id AND (m.alt_text IS NOT NULL OR m.extract_text IS NOT NULL))")


def link_texts(item: str = "i", sep: str = ": ") -> str:
    """"title: description" of every link that has a title (from the post's card or kosha.link_previews)."""
    return (f"(SELECT string_agg(concat_ws('{sep}', l.title, l.description), E'\\n' ORDER BY l.position) FROM item_links l "
            f"WHERE l.item_id = {item}.id AND l.title IS NOT NULL)")
