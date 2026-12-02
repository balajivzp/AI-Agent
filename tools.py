import psycopg
from google.genai import types


CATEGORIES = ("billing", "bug", "feature", "password", "ambiguous")
MAX_REPLY_LENGTH = 1500
MAX_ESCALATION_REASON_LENGTH = 500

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




def approve_action(ticket_id, action, text):
    print(f"\nProposed {action} for ticket {ticket_id}\n{text!r}")
    try:
        answer = input("Type yes to approve, or press Enter to reject: ")
    except EOFError:
        return False
    return answer.strip().lower() == "yes"

def send_reply(conn, args, assigned_ticket_id, *, dry_run=False):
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
    if dry_run:
        return {"status": "reply_proposed", "ticket_id": ticket_id, "message": message}

    if not approve_action(ticket_id, "reply", message):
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

def escalate(conn, args, assigned_ticket_id, *, dry_run=False):
    """Ask for a concrete reason so the reviewer can judge the proposed routing."""
    ticket_id = args["ticket_id"]
    reason = args["reason"]

    if type(ticket_id) is not int or ticket_id != assigned_ticket_id:
        return {"error": f"Use the assigned integer ticket_id {assigned_ticket_id}."}
    if not isinstance(reason, str) or "\x00" in reason:
        return {"error": "The escalation reason must be text without null characters."}

    reason = reason.strip()
    if not 1 <= len(reason) <= MAX_ESCALATION_REASON_LENGTH:
        return {
            "error": f"Write a reason between 1 and {MAX_ESCALATION_REASON_LENGTH} characters."
        }
    if dry_run:
        return {"status": "escalation_proposed", "ticket_id": ticket_id, "reason": reason}

    if not approve_action(ticket_id, "escalation", reason):
        print("Escalation rejected. No change saved.")
        return {
            "status": "rejected",
            "message": "The reviewer declined escalation. Reconsider your recommendation.",
        }

    row = conn.execute(
        """
        UPDATE tickets
        SET status = 'escalated',
            assigned_queue = 'human_support',
            escalation_reason = %s
        WHERE id = %s AND status = 'open'
        RETURNING id
        """,
        (reason, ticket_id),
    ).fetchone()

    if row is None:
        return {"error": f"Ticket {ticket_id} is no longer open."}

    return {"status": "escalated", "ticket_id": ticket_id}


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
    "escalate": declare(
        "escalate",
        "Propose routing the assigned ticket to human support. "
        "Give a concrete reason for the reviewer. Human approval is required.",
        {
            "ticket_id": {"type": "integer"},
            "reason": {"type": "string", "maxLength": MAX_ESCALATION_REASON_LENGTH},
        },
        ["ticket_id", "reason"],
    ),
}

HANDLERS = {
    "get_ticket": get_ticket,
    "search_tickets": search_tickets,
    "get_customer_history": get_customer_history,
    "get_refund_policy": get_refund_policy,
    "send_reply": send_reply,
    "escalate": escalate,
}


def dispatch_tool(conn, name, args, assigned_ticket_id, *, dry_run=False):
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
        handler = HANDLERS[name]
        if name in {"send_reply", "escalate"}:
            return handler(conn, args, assigned_ticket_id, dry_run=dry_run)
        return handler(conn, args, assigned_ticket_id)
    except psycopg.Error:
        return {"error": f"PostgreSQL could not complete {name}."}
