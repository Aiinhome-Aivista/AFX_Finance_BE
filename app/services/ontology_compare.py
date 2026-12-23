"""Step 4: KG Temp 1 (Business Input) versus KG Temp 2 (Data Input), each read as changes to their common base."""
import re

CHOICES = ("kg_temp_1", "kg_temp_2")
MAX_NOTE = 2000


def _key(node):
    return node.get("key") or node.get("id")


def _name(node):
    return node.get("name") or node.get("n") or _key(node)


def _definition(node):
    return node.get("definition") or node.get("def") or ""


def _strings(values):
    out = []
    for v in values or []:
        if isinstance(v, dict):
            v = v.get("name") or v.get("formula")
        if v:
            out.append(str(v))
    return out


def _attributes(node):
    return _strings(node.get("attributes") or node.get("a"))


def _formulas(node):
    return _strings(node.get("formulas") or node.get("f"))


_CODE = re.compile(r"^[A-Z][A-Z0-9]{1,11}$")  # BANKN, BELNR, BUKRS: a raw SAP field code, not a business concept


def is_technical(name, columns=frozenset(), base_entity=False):
    """Raw database field codes (BANKN, BELNR, snake_case_columns ...) are not entities a reviewer can decide on."""
    n = str(name or "").strip()
    if not n:
        return False
    if n.upper() in columns or n in columns:
        return True
    if base_entity or " " in n:
        return False
    return bool(_CODE.match(n)) or bool(re.fullmatch(r"[A-Za-z0-9]+(_[A-Za-z0-9]+)+", n))


def explain_data(name, definition, sources):
    """What the Data Input found, in plain words: what it is, which table and column, and example values."""
    if not sources:
        return ""
    parts = []
    for s in sources[:3]:
        cols = s.get("columns") or []
        where = f"the table “{s['table']}”" if s.get("table") else "the uploaded file"
        text = f"In {where} (file {s.get('file')})"
        if cols:
            shown = []
            for c in cols[:4]:
                ex = (s.get("samples") or {}).get(c)
                shown.append(f"“{c}”" + (f" with values such as {', '.join(map(str, ex))}" if ex else ""))
            text += f", the column{'s' if len(shown) > 1 else ''} " + "; ".join(shown)
        else:
            text += f", mentions of {name}"
        parts.append(text)
    meaning = f"{name} {('means ' + definition.rstrip('.')) if definition else 'is a business concept in this finance model'}."
    return f"{meaning} Your data supports it like this: " + ". ".join(parts) + "."


def side_change(before, after):
    """What one input did to one entity."""
    out = {"status": "unchanged", "renamed_from": None, "definition": None, "attributes_added": [],
           "attributes_removed": [], "formulas_added": [], "formulas_removed": [], "notes_changed": False,
           "data_sources": [], "data_explanation": ""}
    if after is None:
        if before is not None:
            out["status"] = "removed"
        return out
    old = before or {}
    if before is not None and _name(before) != _name(after):
        out["renamed_from"] = _name(before)
    old_def, new_def = _definition(old), _definition(after)
    if old_def != new_def and new_def:
        out["definition"] = {"from": old_def, "to": new_def}
    for field, read in (("attributes", _attributes), ("formulas", _formulas)):
        was, now = read(old), read(after)
        out[f"{field}_added"] = [v for v in now if v not in was]
        out[f"{field}_removed"] = [v for v in was if v not in now]
    out["notes_changed"] = before is not None and (old.get("notes") or None) != (after.get("notes") or None)
    out["data_sources"] = after.get("data_sources") or []
    out["data_explanation"] = explain_data(_name(after), _definition(after) or _definition(old), out["data_sources"])
    if before is None:
        out["status"] = "added"
    elif any(v for k, v in out.items() if k != "status"):
        out["status"] = "changed"
    return out


def _nodes(graph):
    return {_key(n): n for n in graph.get("nodes") or []}


def _edges(graph, alias):
    return {(alias.get(e["source"], e["source"]), alias.get(e["target"], e["target"]), e.get("label", ""))
            for e in graph.get("edges") or []}


def compare(base, business, data):
    """`business` / `data` may be None (no input yet): that side then reports no changes."""
    base_nodes = _nodes(base)
    sides = {"kg_temp_1": _nodes(business) if business else dict(base_nodes),
             "kg_temp_2": _nodes(data) if data else dict(base_nodes)}

    # the same new entity named by both inputs is one item, not two
    norm = lambda n: re.sub(r"[^a-z0-9]", "", _name(n).lower())  # noqa: E731
    business_added = {norm(n): k for k, n in sides["kg_temp_1"].items() if k not in base_nodes}
    alias = {}
    for key, node in list(sides["kg_temp_2"].items()):
        other = business_added.get(norm(node))
        if key not in base_nodes and other and other != key:
            alias[key] = other
            sides["kg_temp_2"][other] = sides["kg_temp_2"].pop(key)
            business_added.pop(norm(node))

    columns = {str(c).upper() for x in ((data or {}).get("extracted") or {}).values()
               for e in x.get("entities", []) for c in e.get("columns", [])}
    technical = set()
    items, names = [], {}
    keys = list(dict.fromkeys([*base_nodes, *sides["kg_temp_1"], *sides["kg_temp_2"]]))
    for key in keys:
        before = base_nodes.get(key)
        first = sides["kg_temp_1"].get(key) or sides["kg_temp_2"].get(key) or before
        names[key] = _name(first)
        if is_technical(names[key], columns, base_entity=before is not None):
            technical.add(key)
            continue  # raw database field: not shown on Review, not counted
        one, two = (side_change(before, sides[s].get(key)) for s in CHOICES)
        if one == two:
            continue  # untouched, or both inputs made the very same change
        items.append({
            "id": f"node:{key}", "key": key, "name": names[key], "group_name": first.get("group_name"),
            "color": first.get("color"),
            "base": None if before is None else {"definition": _definition(before), "attributes": _attributes(before)},
            "kg_temp_1": one, "kg_temp_2": two,
            "conflict": one["status"] != "unchanged" and two["status"] != "unchanged",
        })
    items.sort(key=lambda i: (not i["conflict"], i["kg_temp_1"]["status"] == "unchanged", i["name"].lower()))

    base_edges = _edges(base, {})
    one_edges = _edges(business, {}) if business else base_edges
    two_edges = _edges(data, alias) if data else base_edges

    def status(edge, edges):
        if (edge in edges) == (edge in base_edges):
            return None
        return "added" if edge in edges else "removed"

    relationships = []
    for edge in sorted(base_edges | one_edges | two_edges):
        one, two = status(edge, one_edges), status(edge, two_edges)
        if one != two:
            source, target, label = edge
            if source in technical or target in technical:
                continue
            relationships.append({"id": f"edge:{source}|{target}|{label}", "source_name": names.get(source, source),
                                  "target_name": names.get(target, target), "label": label,
                                  "kg_temp_1": one, "kg_temp_2": two})
    return {"items": items, "relationships": relationships}
