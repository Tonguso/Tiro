"""Independent ASS tracks. No burn-in and no player dependency."""


def ass_time(seconds):
    cs = max(0, round(float(seconds) * 100))
    return f'{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}'


ROW_CHARS = 18      # a row of Chinese/Japanese text; a longer line is shown on two rows
CONTINUE_GAP = 0.3  # s: a line left empty this close after the previous one is that line's sentence continuing
_BREAK_AFTER = set(' 、，。？！；：,.?!;:…」』）)')


def is_cjk(text):
    return sum('぀' <= ch <= '鿿' or '가' <= ch <= '힯' for ch in text) > len(text) / 2


def wrap(text):
    """Chinese/Japanese/Korean lines longer than ROW_CHARS on two rows, broken after the punctuation or space
    nearest the middle (else at the middle), so the player never breaks them where it likes."""
    if '\n' in text or len(text) <= ROW_CHARS or not is_cjk(text):
        return text
    mid = len(text) / 2
    cands = [i + 1 for i, ch in enumerate(text[:-1]) if ch in _BREAK_AFTER and abs(i + 1 - mid) <= len(text) / 4]
    cut = min(cands, key=lambda i: abs(i - mid)) if cands else round(mid)
    return text[:cut].rstrip() + '\n' + text[cut:].lstrip()


def visible(cues, text_of):
    """[{'start', 'end', 'text', 'cue'}] for every line with text. text_of(index, cue) gives the text: None when
    there is no translation (the line is skipped), '' when the translator left it empty on purpose: then the line
    before, if it ends right before, stays up through it (its sentence was given there whole)."""
    out, last = [], -1  # last: index of the cue the previous shown line reaches to
    for i, cue in enumerate(cues):
        text = text_of(i, cue)
        if text is None:
            continue
        text = str(text).strip()
        start, end = float(cue['start']), float(cue['end'])
        if not text:
            ev = out[-1] if out else None
            if ev and last == i - 1 and start - ev['end'] < CONTINUE_GAP and end - ev['start'] <= 7.0:
                ev['end'] = max(ev['end'], end)
                last = i
            continue
        out.append({'start': start, 'end': end, 'text': wrap(text), 'cue': cue})
        last = i
    return out


def render_ass(cues, font, size, lines=None, geometry=None):
    import math
    # The canvas always follows the video's display shape; size mode only picks Fontsize.
    if geometry is None:
        raise ValueError('ASS canvas requires video geometry')
    width, height, sar, rotation = geometry
    if any(not math.isfinite(v) for v in geometry) or min(width, height, sar) <= 0 or rotation % 90:
        raise ValueError('Invalid video display geometry')
    display_width, display_height = width * sar, height
    if rotation % 180:
        display_width, display_height = display_height, display_width
    aspect = display_width / display_height
    play_x = max(1, round(1080 * aspect))
    if size == 'auto':
        size = round(54 * min(aspect, 1), 2)
    elif type(size) is not int or not 8 <= size <= 144:
        raise ValueError('Invalid manual ASS size')
    if not font or any(c in font for c in ',\r\n\x00') or not 0 < size:
        raise ValueError('Invalid ASS style')
    header = (f'[Script Info]\nScriptType: v4.00+\nPlayResX: {play_x}\nPlayResY: 1080\n'
              'WrapStyle: 0\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n'
              'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, '
              'Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, '
              'Alignment, MarginL, MarginR, MarginV, Encoding\n'
              f'Style: Default,{font},{size:g},&H00FFFFFF,&H000000FF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,2,1,2,60,60,45,1\n'
              '\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n')
    events = []
    def text_of(i, cue):
        return cue['text'] if lines is None else lines.get(str(cue.get('id', i)))

    for ev in visible(cues, text_of):
        cue = ev['cue']
        # Full-width braces/backslash cannot inject ASS override commands, including \\N.
        text = ev['text'].replace('\\', '＼').replace('{', '｛').replace('}', '｝')
        text = text.replace('\r\n', '\n').replace('\r', '\n').replace('\n', r'\N')
        if ev['end'] > ev['start']:
            speaker = str(cue.get('speaker') or '').replace(',', '，').replace('\r', ' ').replace('\n', ' ')
            events.append(f"Dialogue: 0,{ass_time(ev['start'])},{ass_time(ev['end'])},Default,{speaker},0,0,0,,{text}\n")
    return header + ''.join(events)
