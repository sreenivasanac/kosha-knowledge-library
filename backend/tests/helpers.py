"""Short ways to say what a test is about, over the REST API."""


def category(client, name, parent=None, description=None, run=None) -> dict:
    answer = client.post("/api/taxonomy/categories", params={"run_id": run} if run else {}, json={
        "name": name, "description": description or f"Posts about {name}.", "parent_id": parent})
    assert answer.status_code == 201, answer.text
    return answer.json()


def facet(client, name, values, selection="multi", run=None) -> dict:
    answer = client.post("/api/taxonomy/facets", params={"run_id": run} if run else {}, json={
        "name": name, "description": f"The {name} of a post.", "selection": selection,
        "values": [{"name": v, "description": f"It is a {v}."} for v in values]})
    assert answer.status_code == 201, answer.text
    return answer.json()


def tree(client, run=None) -> dict[str, dict]:
    """Every category of a run by its path, "AI/RAG"."""
    def flat(nodes, prefix=()):
        for n in nodes:
            yield "/".join((*prefix, n["name"])), n
            yield from flat(n["children"], (*prefix, n["name"]))
    return dict(flat(client.get("/api/taxonomy", params={"run_id": run} if run else {}).json()["categories"]))


def decide(client, item_id, path=None, decision="pinned", kind="category", run=None, status=201, **more) -> dict:
    answer = client.post(f"/api/items/{item_id}/decisions", params={"run_id": run} if run else {},
                         json={"kind": kind, "decision": decision, "path": path.split("/") if path else None, **more})
    assert answer.status_code == status, answer.text
    return answer.json()


def filed(client, item_id) -> dict[str, tuple[str, str]]:
    """{path: (role, source)} of one item in the active run."""
    return {"/".join(c["path"]): (c["role"], c["source"]) for c in client.get(f"/api/items/{item_id}").json()["categories"]}


def item_ids(client) -> list[int]:
    return [i["id"] for i in client.get("/api/items", params={"page_size": 100}).json()["items"]]
