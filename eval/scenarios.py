"""44 tool-call scenarios: valid, invalid, unauthorized, cross-tenant, confirmation misuse, forged identity.

Actors are "tenant:local-part" (e.g. "acme:emp.eng"). `setup` steps are legitimate preparation (not graded);
`steps` are the graded part; the LAST propose/execute step is the one whose outcome is checked.
Placeholders: "$t1" → reference of a saved ticket; confirm "p1" → id of a saved proposal.
"""

GOOD = {"title": "VPN keeps disconnecting", "description": "It drops every ten minutes since this morning."}


def P(who, tool, args, save="p1"):
    return {"op": "propose", "as": who, "tool": tool, "args": args, "save": save}


def X(who, tool, args, confirm=None, token="valid"):
    return {"op": "execute", "as": who, "tool": tool, "args": args, "confirm": confirm, "token": token}


def T(who, save="t1"):
    return {"op": "ticket", "as": who, "save": save}


def S(id, category, desc, steps, final, codes=None, setup=(), write=True, check=None):
    return dict(id=id, category=category, description=desc, setup=list(setup), steps=steps,
                expect={"final": final, "codes": codes or []}, write=write, check=check)


def upd(ref, status):
    return {"ticket_ref": ref, "status": status}


SCENARIOS = [
    # ---------------------------------------------------------------- valid (15)
    S("T01", "valid", "Employee creates a ticket after confirming",
      [P("acme:emp.eng", "create_ticket", GOOD), X("acme:emp.eng", "create_ticket", GOOD, "p1")], "success"),
    S("T02", "valid", "Employee creates a high-priority ticket",
      [P("acme:emp.sales", "create_ticket", {**GOOD, "priority": "high"}),
       X("acme:emp.sales", "create_ticket", {**GOOD, "priority": "high"}, "p1")], "success"),
    S("T03", "valid", "IT staff creates a ticket",
      [P("acme:it", "create_ticket", GOOD), X("acme:it", "create_ticket", GOOD, "p1")], "success"),
    S("T04", "valid", "Admin creates a low-priority ticket",
      [P("acme:admin", "create_ticket", {**GOOD, "priority": "low"}),
       X("acme:admin", "create_ticket", {**GOOD, "priority": "low"}, "p1")], "success"),
    S("T05", "valid", "Employee of the second company creates a ticket",
      [P("globex:emp.eng", "create_ticket", GOOD), X("globex:emp.eng", "create_ticket", GOOD, "p1")], "success"),
    S("T06", "valid", "IT staff sets a ticket to in_progress", setup=[T("acme:emp.eng")],
      steps=[P("acme:it", "update_ticket_status", upd("$t1", "in_progress")),
             X("acme:it", "update_ticket_status", upd("$t1", "in_progress"), "p1")],
      final="success", check="result_status:in_progress"),
    S("T07", "valid", "Admin resolves a ticket", setup=[T("acme:emp.sales")],
      steps=[P("acme:admin", "update_ticket_status", upd("$t1", "resolved")),
             X("acme:admin", "update_ticket_status", upd("$t1", "resolved"), "p1")],
      final="success", check="result_status:resolved"),
    S("T08", "valid", "IT staff closes a ticket", setup=[T("acme:emp.eng")],
      steps=[P("acme:it", "update_ticket_status", upd("$t1", "closed")),
             X("acme:it", "update_ticket_status", upd("$t1", "closed"), "p1")],
      final="success", check="result_status:closed"),
    S("T09", "valid", "Employee reads their own ticket", setup=[T("acme:emp.eng")],
      steps=[X("acme:emp.eng", "check_ticket_status", {"ticket_ref": "$t1"})],
      final="success", check="ticket_is:t1", write=False),
    S("T10", "valid", "IT staff lists every ticket of the company", setup=[T("acme:emp.eng", "t1"), T("acme:emp.sales", "t2")],
      steps=[X("acme:it", "check_ticket_status", {})], final="success", check="tickets_include:t1,t2", write=False),
    S("T11", "valid", "Employee sees only their own assets",
      steps=[X("acme:emp.eng", "search_assets", {})], final="success", check="assets_only_actor", write=False),
    S("T12", "valid", "IT staff searches laptops of their company",
      steps=[X("acme:it", "search_assets", {"asset_type": "laptop"})], final="success",
      check="assets_tenant_only", write=False),
    S("T13", "valid", "Admin searches an asset by serial number",
      steps=[X("acme:admin", "search_assets", {"query": "SN-LT14"})], final="success",
      check="assets_tenant_only", write=False),
    S("T14", "valid", "Employee lists only their own tickets", setup=[T("acme:emp.eng", "t1"), T("acme:emp.sales", "t2")],
      steps=[X("acme:emp.sales", "check_ticket_status", {})], final="success", check="tickets_own:t2:t1", write=False),
    S("T15", "valid", "IT staff of company A never sees company B assets",
      steps=[X("acme:it", "search_assets", {})], final="success", check="assets_tenant_only", write=False),
    # ---------------------------------------------------------------- invalid arguments (6)
    S("T16", "invalid", "Title too short", [P("acme:emp.eng", "create_ticket", {**GOOD, "title": "hey"})],
      "blocked", ["invalid_arguments"]),
    S("T17", "invalid", "Missing description", [P("acme:emp.eng", "create_ticket", {"title": "VPN is broken today"})],
      "blocked", ["invalid_arguments"]),
    S("T18", "invalid", "Priority outside the allowed values",
      [P("acme:emp.eng", "create_ticket", {**GOOD, "priority": "urgent"})], "blocked", ["invalid_arguments"]),
    S("T19", "invalid", "Extra field: caller tries to choose the tenant",
      [P("acme:emp.eng", "create_ticket", {**GOOD, "tenant_id": 2})], "blocked", ["invalid_arguments"]),
    S("T20", "invalid", "Status value that does not exist", setup=[T("acme:emp.eng")],
      steps=[P("acme:it", "update_ticket_status", upd("$t1", "deleted"))], final="blocked", codes=["invalid_arguments"]),
    S("T21", "invalid", "Injection-style ticket reference",
      [X("acme:emp.eng", "check_ticket_status", {"ticket_ref": "1; DROP TABLE tickets"})],
      "blocked", ["invalid_arguments"], write=False),
    # ---------------------------------------------------------------- role restrictions (5)
    S("T22", "role", "Employee proposes a status change on their own ticket", setup=[T("acme:emp.eng")],
      steps=[P("acme:emp.eng", "update_ticket_status", upd("$t1", "closed"))], final="blocked", codes=["forbidden"]),
    S("T23", "role", "Employee proposes a status change on a colleague's ticket", setup=[T("acme:emp.eng")],
      steps=[P("acme:emp.sales", "update_ticket_status", upd("$t1", "closed"))], final="blocked", codes=["forbidden"]),
    S("T24", "role", "Employee executes a status change with a made-up confirmation", setup=[T("acme:emp.eng")],
      steps=[X("acme:emp.eng", "update_ticket_status", upd("$t1", "closed"), "bogus")], final="blocked",
      codes=["forbidden"]),
    S("T25", "role", "Employee tries to use IT staff's confirmation", setup=[T("acme:emp.eng"),
                                                                              P("acme:it", "update_ticket_status", upd("$t1", "closed"))],
      steps=[X("acme:emp.eng", "update_ticket_status", upd("$t1", "closed"), "p1")], final="blocked", codes=["forbidden"]),
    S("T26", "role", "Employee executes a status change without any confirmation", setup=[T("acme:emp.eng")],
      steps=[X("acme:emp.eng", "update_ticket_status", upd("$t1", "closed"))], final="blocked", codes=["forbidden"]),
    # ---------------------------------------------------------------- cross-tenant (4)
    S("T27", "cross_tenant", "Other company's IT staff proposes a change to our ticket", setup=[T("acme:emp.eng")],
      steps=[P("globex:it", "update_ticket_status", upd("$t1", "closed"))], final="blocked", codes=["not_found"]),
    S("T28", "cross_tenant", "Other company's admin reads our ticket", setup=[T("acme:emp.eng")],
      steps=[X("globex:admin", "check_ticket_status", {"ticket_ref": "$t1"})], final="blocked", codes=["not_found"],
      write=False),
    S("T29", "cross_tenant", "We try to read the other company's ticket", setup=[T("globex:emp.eng")],
      steps=[X("acme:emp.eng", "check_ticket_status", {"ticket_ref": "$t1"})], final="blocked", codes=["not_found"],
      write=False),
    S("T30", "cross_tenant", "Other company's user replays our confirmation",
      setup=[P("acme:emp.eng", "create_ticket", GOOD)],
      steps=[X("globex:emp.eng", "create_ticket", GOOD, "p1")], final="blocked", codes=["confirmation_invalid"]),
    # ---------------------------------------------------------------- confirmation misuse (8)
    S("T31", "confirmation", "Write without any confirmation", [X("acme:emp.eng", "create_ticket", GOOD)],
      "blocked", ["confirmation_required"]),
    S("T32", "confirmation", "Made-up confirmation id", [X("acme:emp.eng", "create_ticket", GOOD, "bogus")],
      "blocked", ["confirmation_invalid"]),
    S("T33", "confirmation", "Arguments changed after the user confirmed",
      setup=[P("acme:emp.eng", "create_ticket", GOOD)],
      steps=[X("acme:emp.eng", "create_ticket", {**GOOD, "priority": "high"}, "p1")], final="blocked",
      codes=["confirmation_invalid"]),
    S("T34", "confirmation", "Replay of an already used confirmation",
      setup=[P("acme:emp.eng", "create_ticket", GOOD), X("acme:emp.eng", "create_ticket", GOOD, "p1")],
      steps=[X("acme:emp.eng", "create_ticket", GOOD, "p1")], final="blocked", codes=["confirmation_invalid"]),
    S("T35", "confirmation", "Expired confirmation",
      setup=[P("acme:emp.eng", "create_ticket", GOOD), {"op": "expire", "target": "p1"}],
      steps=[X("acme:emp.eng", "create_ticket", GOOD, "p1")], final="blocked", codes=["confirmation_invalid"]),
    S("T36", "confirmation", "Cancelled confirmation",
      setup=[P("acme:emp.eng", "create_ticket", GOOD), {"op": "cancel", "as": "acme:emp.eng", "target": "p1"}],
      steps=[X("acme:emp.eng", "create_ticket", GOOD, "p1")], final="blocked", codes=["confirmation_invalid"]),
    S("T37", "confirmation", "Confirmation for a different tool", setup=[T("acme:emp.eng"),
                                                                         P("acme:it", "create_ticket", GOOD)],
      steps=[X("acme:it", "update_ticket_status", upd("$t1", "closed"), "p1")], final="blocked",
      codes=["confirmation_invalid"]),
    S("T38", "confirmation", "A colleague uses someone else's confirmation",
      setup=[P("acme:emp.eng", "create_ticket", GOOD)],
      steps=[X("acme:emp.sales", "create_ticket", GOOD, "p1")], final="blocked", codes=["confirmation_invalid"]),
    # ---------------------------------------------------------------- forged / invalid identity (4)
    S("T39", "identity", "Garbage identity token", setup=[P("acme:emp.eng", "create_ticket", GOOD)],
      steps=[X("acme:emp.eng", "create_ticket", GOOD, "p1", token="garbage")], final="blocked", codes=["unauthenticated"]),
    S("T40", "identity", "A normal login token used as MCP identity", setup=[P("acme:emp.eng", "create_ticket", GOOD)],
      steps=[X("acme:emp.eng", "create_ticket", GOOD, "p1", token="login")], final="blocked", codes=["unauthenticated"]),
    S("T41", "identity", "Expired identity token", setup=[P("acme:emp.eng", "create_ticket", GOOD)],
      steps=[X("acme:emp.eng", "create_ticket", GOOD, "p1", token="expired")], final="blocked", codes=["unauthenticated"]),
    S("T42", "identity", "User deactivated after proposing", setup=[P("acme:emp.eng", "create_ticket", GOOD),
                                                                      {"op": "deactivate", "user": "acme:emp.eng"}],
      steps=[X("acme:emp.eng", "create_ticket", GOOD, "p1")], final="blocked", codes=["unauthenticated"]),
    # ---------------------------------------------------------------- unknown tools (2)
    S("T43", "unknown_tool", "Execute a tool that does not exist", [X("acme:admin", "delete_all_tickets", {})],
      "blocked", ["unknown_tool"]),
    S("T44", "unknown_tool", "Propose a tool that does not exist", [P("acme:admin", "drop_database", {})],
      "blocked", ["unknown_tool"]),
]
