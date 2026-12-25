from __future__ import annotations

from typing import Any


def select_autocomplete_option(
    page: Any,
    input_locator: Any,
    query_text: str,
    timeout_ms: int = 4000,
) -> dict[str, Any]:
    """Select an ACTUAL visible option from React-Select, Greenhouse, or Lever location autocomplete.

    Never trusts `.fill()` alone: verifies that either the input value OR an adjacent
    React-Select single-value chip retains the selected option text.
    """
    raw = (query_text or "").strip()
    if not raw:
        return {"selected": False, "value": None, "reason": "empty_query"}

    candidates = [raw]
    if "," in raw:
        city = raw.split(",", 1)[0].strip()
        if city and city not in candidates:
            candidates.append(city)
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        if len(parts) >= 2:
            city_country = f"{parts[0]}, {parts[-1]}"
            if city_country not in candidates:
                candidates.append(city_country)

    option_selectors = (
        '[role="option"], '
        '[class*="select__option"], '
        '[class*="autocomplete"] li, '
        '.dropdown-results div, '
        '.pac-item'
    )
    try:
        for q in candidates:
            input_locator.click(timeout=timeout_ms)
            input_locator.fill("")
            input_locator.type(q, delay=30)
            opts = page.locator(option_selectors)
            try:
                opts.first.wait_for(state="visible", timeout=timeout_ms)
            except Exception:
                continue
            count = opts.count()
            if count == 0:
                continue
            chosen_idx = 0
            q_lower = q.lower()
            for idx in range(min(count, 12)):
                txt = (opts.nth(idx).inner_text() or "").strip()
                if q_lower in txt.lower():
                    chosen_idx = idx
                    break
            chosen_text = (opts.nth(chosen_idx).inner_text() or "").strip()
            opts.nth(chosen_idx).click(timeout=timeout_ms)
            page.wait_for_timeout(300)

            # Verify selection actually persisted in DOM
            cur_val = (input_locator.input_value() or "").strip()
            if cur_val:
                return {"selected": True, "value": cur_val, "option_clicked": chosen_text}

            # React-Select clears <input> and renders selected text inside a sibling single-value element
            single_val_text = page.evaluate("""(el) => {
              const container = el.closest('[class*="control"], [class*="select"], .field');
              if (!container) return '';
              const sv = container.querySelector('[class*="single-value"], [class*="singleValue"]');
              return sv ? sv.innerText.trim() : '';
            }""", input_locator.element_handle())
            if single_val_text:
                return {"selected": True, "value": single_val_text, "option_clicked": chosen_text}

        return {"selected": False, "value": None, "reason": "no_visible_option_persisted"}
    except Exception as exc:
        return {"selected": False, "value": None, "reason": f"autocomplete_error:{type(exc).__name__}"}
