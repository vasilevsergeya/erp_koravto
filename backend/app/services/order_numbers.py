"""Order numbers for customer-facing slots and comparison within one namespace."""


def display_number(value):
    """The template supplies the prefix. Keep spelling, punctuation and leading zeros."""
    return "".join(str(value or "").split()).lstrip("#№")


def number_key(value):
    return display_number(value).casefold()


def customer_number(order):
    return (
        display_number(order.get("sales_channel_number"))
        or display_number(order.get("number"))
        or display_number(order.get("number_1c"))
    )


def matches_reference(order, field, key):
    # A generic reference searches both web fields. Only a 1C label selects number_1c.
    fields = ("number", "sales_channel_number") if field == "number" else (field,)
    return bool(key) and any(number_key(order.get(k)) == key for k in fields)
