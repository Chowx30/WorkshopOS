def safe_csv_text(value):
    text = str(value)
    # Prefix dangerous cells with an apostrophe so spreadsheet apps treat them as text.
    probe = text.lstrip(' \t\r\n\v\f\x00\ufeff')
    if text.startswith(('\t', '\r', '\n')) or probe.startswith(('=', '+', '-', '@')):
        return "'" + text
    return text
