import psycopg
from google.genai import types


CATEGORIES = ("billing", "bug", "feature", "password", "ambiguous")

REFUND_POLICIES = {
    "basic": "Billing can review a first purchase within 7 days.",
    "pro": "Billing can review a first purchase within 14 days.",
    "enterprise": (
        "Refund terms depend on the signed contract. "
        "Ask the customer to contact their account manager."
    ),
}


def get_ticket(conn, args, assigned_ticket_id):
    """Say 'assigned ticket' to direct Gemini to the ticket it was given."""
    ticket_id = args["ticket_id"]
    if type(ticket_id) is not int or ticket_id != assigned_ticket_id:
        return {"error": f"Use the assigned integer ticket_id {assigned_ticket_id}."}

    row = conn.execute(
        """
        SELECT t.id AS ticket_id, t.subject, left(t.body, 2400) AS body,
               t.status, c.id AS customer_id, c.name, c.plan
        FROM tickets AS t
        JOIN customers AS c ON c.id = t.customer_id
        WHERE t.id = %s
        """,
        (ticket_id,),
    ).fetchone()

    if row is None:
        return {"error": f"No ticket found with ID {ticket_id}."}
    return {"ticket": row}


def search_tickets(conn, args, assigned_ticket_id):
    """Say 'resolved tickets' so Gemini looks for evidence from completed cases."""
    query = args["query"]
    category = args.get("category")

    if not isinstance(query, str) or not query.strip() or len(query) > 120:
        return {"error": "Use a nonempty query of up to 120 characters."}
    if "\x00" in query:
        return {"error": "Use a query without null characters."}
    if "category" in args and category not in CATEGORIES:
        return {"error": f"Choose a category from {', '.join(CATEGORIES)}, or omit it."}

    rows = conn.execute(
        """
        SELECT left(t.subject, 160) AS subject, left(t.body, 200) AS excerpt,
               t.category, left(h.summary, 220) AS resolution
        FROM tickets AS t
        JOIN ticket_history AS h ON h.ticket_id = t.id
        WHERE t.status = 'resolved'
          AND strpos(lower(t.subject || ' ' || t.body || ' ' || h.summary),
                     lower(%s)) > 0
          AND (%s::text IS NULL OR t.category = %s)
        ORDER BY h.resolved_at DESC, t.id
        LIMIT 5
        """,
        (query.strip(), category, category),
    ).fetchall()
    return {"matches": rows}


def get_customer_history(conn, args, assigned_ticket_id):
    """Refer to get_ticket so Gemini can find the correct customer ID first."""
    customer_id = args["customer_id"]
    assigned = conn.execute(
        "SELECT customer_id FROM tickets WHERE id = %s",
        (assigned_ticket_id,),
    ).fetchone()

    if assigned is None:
        return {"error": "The assigned ticket has no customer record."}
    if type(customer_id) is not int or customer_id != assigned["customer_id"]:
        return {"error": "Use the customer_id returned by get_ticket for the assigned ticket."}

    rows = conn.execute(
        """
        SELECT ticket_id, left(summary, 220) AS summary, resolved_at::text
        FROM ticket_history
        WHERE customer_id = %s
        ORDER BY resolved_at DESC, ticket_id
        LIMIT 5
        """,
        (customer_id,),
    ).fetchall()
    return {"history": rows}


def get_refund_policy(conn, args, assigned_ticket_id):
    """Say 'read refund policy' so Gemini treats it as a policy lookup."""
    plan = args["plan"]
    if not isinstance(plan, str) or plan not in REFUND_POLICIES:
        return {"error": "Choose a plan from basic, pro, or enterprise."}
    return {"plan": plan, "policy": REFUND_POLICIES[plan]}

MAX_REPLY_LENGTH = 1500


def send_reply(conn, args, assigned_ticket_id):
    """Say 'propose' so Gemini knows terminal approval controls the write."""
    ticket_id = args["ticket_id"]
    message = args["message"]

    if type(ticket_id) is not int or ticket_id != assigned_ticket_id:
        return {"error": f"Use the assigned integer ticket_id {assigned_ticket_id}."}

    if not isinstance(message, str) or "\x00" in message:
        return {"error": "The reply must be text without null characters."}

    message = message.strip()
    if not 1 <= len(message) <= MAX_REPLY_LENGTH:
        return {"error": f"Write a reply between 1 and {MAX_REPLY_LENGTH} characters."}

    print(f"\nProposed reply for ticket {ticket_id}\n{message!r}")
    try:
        approved = input("Type yes to save this reply, or press Enter to reject: ")
    except EOFError:
        approved = ""

    if approved.strip().lower() != "yes":
        print("Reply rejected. No reply saved.")
        return {
            "status": "rejected",
            "message": "The reviewer declined this draft. Revise it before proposing again.",
        }

    row = conn.execute(
        """
        UPDATE tickets
        SET reply_message = %s, status = 'replied'
        WHERE id = %s AND status = 'open'
        RETURNING id
        """,
        (message, ticket_id),
    ).fetchone()

    if row is None:
        return {"error": f"Ticket {ticket_id} is no longer open. Stop proposing replies."}

    return {"status": "replied", "ticket_id": ticket_id}


def declare(name, description, properties, required):
    return types.FunctionDeclaration(
        name=name,
        description=description,
        parameters_json_schema={
            "type": "object",
            "properties": properties,
            "required": required,
        },
    )


DECLARATIONS = {
    "get_ticket": declare(
        "get_ticket",
        "Read the assigned support ticket and its customer's name, ID, and plan.",
        {"ticket_id": {"type": "integer"}},
        ["ticket_id"],
    ),
    "search_tickets": declare(
        "search_tickets",
        "Search resolved support tickets using a short phrase. Category is optional.",
        {
            "query": {"type": "string", "maxLength": 120},
            "category": {"type": "string", "enum": list(CATEGORIES)},
        },
        ["query"],
    ),
    "get_customer_history": declare(
        "get_customer_history",
        "Read recent resolved issues for the customer identified by get_ticket.",
        {"customer_id": {"type": "integer"}},
        ["customer_id"],
    ),
    "get_refund_policy": declare(
        "get_refund_policy",
        "Read the refund policy for the customer's plan before drafting a refund-policy answer.",
        {"plan": {"type": "string", "enum": list(REFUND_POLICIES)}},
        ["plan"],
    ),
        "send_reply": declare(
        "send_reply",
        "Propose a customer-facing reply for the assigned ticket. "
        "A human must approve it before it is saved.",
        {
            "ticket_id": {"type": "integer"},
            "message": {"type": "string", "maxLength": MAX_REPLY_LENGTH},
        },
        ["ticket_id", "message"],
    ),
}

HANDLERS = {
    "get_ticket": get_ticket,
    "search_tickets": search_tickets,
    "get_customer_history": get_customer_history,
    "get_refund_policy": get_refund_policy,
    "send_reply": send_reply,
}


def dispatch_tool(conn, name, args, assigned_ticket_id):
    declaration = DECLARATIONS.get(name)
    if declaration is None:
        return {"error": f"Unknown tool. Choose from {', '.join(DECLARATIONS)}."}
    if not isinstance(args, dict):
        return {"error": "Tool arguments must be a JSON object."}

    schema = declaration.parameters_json_schema
    missing = set(schema["required"]) - args.keys()
    extra = args.keys() - schema["properties"].keys()
    if missing:
        return {"error": f"Missing required arguments: {', '.join(sorted(missing))}."}
    if extra:
        return {"error": f"Unknown arguments: {', '.join(sorted(extra))}."}

    try:
        return HANDLERS[name](conn, args, assigned_ticket_id)
    except psycopg.Error:
        return {"error": f"PostgreSQL could not complete {name}."}