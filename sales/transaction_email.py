from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string


def send_transaction_email(subject, recipient, *, category, headline, paragraphs, facts=(),
                           name="", action="", url="", note="", fail_silently=False):
    lines = ([f"Olá, {name}."] if name else []) + list(paragraphs)
    if facts:
        lines.append("\n".join(f"{label}: {value}" for label, value in facts))
    if url:
        lines.append(f"{action}\n{url}")
    if note:
        lines.append(note)
    message = EmailMultiAlternatives(subject=subject, body="\n\n".join(lines), to=[recipient])
    message.attach_alternative(render_to_string("sales/transaction_email.html", {
        "category": category, "headline": headline, "preview": paragraphs[0], "name": name,
        "paragraphs": paragraphs, "facts": facts, "action": action, "url": url, "note": note,
    }), "text/html")
    return message.send(fail_silently=fail_silently)
