#!/usr/bin/env python3
"""An original letterpress-style world front page. Python standard library only.

Draws at the final 1024px resolution. Small glyph masks alone are sampled at
three subpixels for coverage; the page is never enlarged or downsampled.
The two bundled, unmodified Liberation fonts are licensed under SIL OFL 1.1.
No network, random state, clocks, imaging libraries, or system fonts are used.
"""
import json
import math
import os
from pathlib import Path
import struct
import zlib

WIDTH = HEIGHT = 1024
ROOT = Path(__file__).resolve().parent
IVORY = (242, 232, 206)
PARCHMENT = (231, 217, 184)
INK = (32, 29, 25)
BURGUNDY = (150, 63, 59)
FOREST = (82, 110, 89)
BLUE = (97, 122, 145)
MUSTARD = (195, 164, 81)
SEPIA = (144, 115, 83)
PALE_INK = (185, 171, 145)
TEXT_LOG = []
ART_LOG = []
MAP_KEY_LOG = []


class Typeface:
    """Read TrueType tables and flatten original quadratic glyph outlines."""
    def __init__(self, filename):
        self.data = (ROOT / 'fonts' / filename).read_bytes()
        d = self.data
        self.tables = {}
        for i in range(self.u16(4)):
            off = 12 + 16 * i
            tag = d[off:off + 4].decode('ascii')
            self.tables[tag] = self.u32(off + 8)
        head = self.tables['head']
        self.em = self.u16(head + 18)
        self.long_loca = self.i16(head + 50) == 1
        hhea = self.tables['hhea']
        self.ascender = self.i16(hhea + 4)
        self.nmetrics = self.u16(hhea + 34)
        cmap = self.tables['cmap']
        choices = []
        for i in range(self.u16(cmap + 2)):
            off = cmap + 4 + i * 8
            platform, encoding = self.u16(off), self.u16(off + 2)
            sub = cmap + self.u32(off + 4)
            if self.u16(sub) == 4:
                choices.append((platform == 3 and encoding == 1, sub))
        if not choices:
            raise ValueError('A Unicode format-4 character map is required.')
        self.cmap = max(choices)[1]
        self.outlines = {}
        self.masks = {}

    def u16(self, at):
        return struct.unpack_from('>H', self.data, at)[0]

    def i16(self, at):
        return struct.unpack_from('>h', self.data, at)[0]

    def u32(self, at):
        return struct.unpack_from('>I', self.data, at)[0]

    def glyph_index(self, char):
        code = ord(char)
        c = self.cmap
        n = self.u16(c + 6) // 2
        ends = c + 14
        starts = ends + 2 * n + 2
        deltas = starts + 2 * n
        ranges = deltas + 2 * n
        for i in range(n):
            end = self.u16(ends + 2 * i)
            if code > end:
                continue
            if code < self.u16(starts + 2 * i):
                break
            delta = self.i16(deltas + 2 * i)
            ro = self.u16(ranges + 2 * i)
            if ro == 0:
                return (code + delta) & 65535
            addr = ranges + 2 * i + ro + 2 * (code - self.u16(starts + 2 * i))
            g = self.u16(addr)
            return (g + delta) & 65535 if g else 0
        raise ValueError('Unsupported character: ' + repr(char))

    def advance(self, char, size):
        glyph = self.glyph_index(char)
        off = self.tables['hmtx'] + min(glyph, self.nmetrics - 1) * 4
        return self.u16(off) * size / self.em

    def width(self, text, size):
        return sum(self.advance(c, size) for c in text)

    def contours(self, glyph):
        if glyph in self.outlines:
            return self.outlines[glyph]
        loca = self.tables['loca']
        start = self.u32(loca + glyph * 4) if self.long_loca else self.u16(loca + glyph * 2) * 2
        end = self.u32(loca + (glyph + 1) * 4) if self.long_loca else self.u16(loca + (glyph + 1) * 2) * 2
        if start == end:
            return []
        p = self.tables['glyf'] + start
        count = self.i16(p)
        if count < 0:
            # The bundled ñ is n + tilde, with native integer XY translations.
            # Support that small compound subset; reject transforms/point matching.
            p += 10
            result = []
            while True:
                flags, child = self.u16(p), self.u16(p + 2)
                p += 4
                if not flags & 2 or flags & 0xC8:
                    raise ValueError('Unsupported composite glyph transform.')
                if flags & 1:
                    dx, dy = self.i16(p), self.i16(p + 2)
                    p += 4
                else:
                    dx, dy = struct.unpack_from('>bb', self.data, p)
                    p += 2
                for contour in self.contours(child):
                    result.append([(x + dx, y + dy, on) for x, y, on in contour])
                if not flags & 0x20:
                    break
            self.outlines[glyph] = result
            return result
        ends = [self.u16(p + 10 + i * 2) for i in range(count)]
        p += 10 + count * 2
        instructions = self.u16(p)
        p += 2 + instructions
        flags = []
        total = ends[-1] + 1 if ends else 0
        while len(flags) < total:
            flag = self.data[p]
            p += 1
            flags.append(flag)
            if flag & 8:
                repeat = self.data[p]
                p += 1
                flags.extend([flag] * repeat)
        coords = []
        for shortbit, samebit in [(2, 16), (4, 32)]:
            values, value = [], 0
            for flag in flags:
                if flag & shortbit:
                    delta = self.data[p]
                    p += 1
                    if not flag & samebit:
                        delta = -delta
                elif flag & samebit:
                    delta = 0
                else:
                    delta = self.i16(p)
                    p += 2
                value += delta
                values.append(value)
            coords.append(values)
        result, first = [], 0
        for last in ends:
            result.append([(coords[0][i], coords[1][i], bool(flags[i] & 1))
                           for i in range(first, last + 1)])
            first = last + 1
        self.outlines[glyph] = result
        return result

    def mask(self, char, size):
        key = (char, size)
        if key in self.masks:
            return self.masks[key]
        contours = self.contours(self.glyph_index(char))
        if not contours:
            value = (0, 0, 0, 0, b'')
            self.masks[key] = value
            return value
        scale = size / self.em
        polygons = []
        for contour in contours:
            pts = [(x * scale, -y * scale, on) for x, y, on in contour]
            # Insert the implicit on-curve point between consecutive controls.
            expanded = []
            for i, pt in enumerate(pts):
                expanded.append(pt)
                nxt = pts[(i + 1) % len(pts)]
                if not pt[2] and not nxt[2]:
                    expanded.append(((pt[0] + nxt[0]) / 2, (pt[1] + nxt[1]) / 2, True))
            pivot = next(i for i, p in enumerate(expanded) if p[2])
            expanded = expanded[pivot:] + expanded[:pivot]
            expanded.append(expanded[0])
            line = [expanded[0][:2]]
            i = 1
            while i < len(expanded):
                q = expanded[i]
                if q[2]:
                    line.append(q[:2])
                    i += 1
                else:
                    a, b = line[-1], expanded[i + 1]
                    steps = max(3, min(18, int(math.dist(a, q[:2]) + math.dist(q[:2], b[:2])) // 2 + 2))
                    for j in range(1, steps + 1):
                        t = j / steps
                        line.append(((1-t)**2*a[0] + 2*t*(1-t)*q[0] + t*t*b[0],
                                     (1-t)**2*a[1] + 2*t*(1-t)*q[1] + t*t*b[1]))
                    i += 2
            polygons.append(line)
        xmin = math.floor(min(x for line in polygons for x, y in line)) - 1
        xmax = math.ceil(max(x for line in polygons for x, y in line)) + 1
        ymin = math.floor(min(y for line in polygons for x, y in line)) - 1
        ymax = math.ceil(max(y for line in polygons for x, y in line)) + 1
        w, h = xmax - xmin, ymax - ymin
        coverage = bytearray(w * h)
        edges = []
        for line in polygons:
            for a, b in zip(line, line[1:] + line[:1]):
                if a[1] != b[1]:
                    edges.append((a, b))
        for sy in range(h * 3):
            y = ymin + (sy + 0.5) / 3
            crossings = []
            for (ax, ay), (bx, by) in edges:
                if min(ay, by) <= y < max(ay, by):
                    crossings.append(ax + (y-ay) * (bx-ax) / (by-ay))
            crossings.sort()
            for j in range(0, len(crossings) - 1, 2):
                left = max(0, math.ceil((crossings[j] - xmin) * 3 - 0.5))
                right = min(w * 3, math.ceil((crossings[j+1] - xmin) * 3 - 0.5))
                row = (sy // 3) * w
                for sx in range(left, right):
                    coverage[row + sx // 3] += 1
        alpha = bytes(round(n * 255 / 9) for n in coverage)
        result = (xmin, ymin, w, h, alpha)
        self.masks[key] = result
        return result


class Page:
    def __init__(self):
        self.pixels = bytearray(WIDTH * HEIGHT * 3)
        # Deterministic, low-amplitude paper fibres, not an overlaid photograph.
        for y in range(HEIGHT):
            for x in range(WIDTH):
                grain = ((x * 73 + y * 151 + (x*y) % 29) % 17 == 0)
                edge = max(0, 17-min(x, y, WIDTH-1-x, HEIGHT-1-y)) // 5
                off = (y * WIDTH + x) * 3
                self.pixels[off:off+3] = bytes(max(0, c - grain * 3 - edge) for c in IVORY)
        self.faces = {
            'r': Typeface('LiberationSerif-Regular.ttf'),
            'b': Typeface('LiberationSerif-Bold.ttf'),
        }

    def pixel(self, x, y, color, alpha=255):
        x, y = int(x), int(y)
        if not (0 <= x < WIDTH and 0 <= y < HEIGHT):
            return
        off = (y * WIDTH + x) * 3
        if alpha == 255:
            self.pixels[off:off+3] = bytes(color)
        elif alpha:
            for i in range(3):
                self.pixels[off+i] = (color[i]*alpha + self.pixels[off+i]*(255-alpha) + 127) // 255

    def rect(self, x, y, w, h, color):
        left, right = max(0, int(x)), min(WIDTH, int(x+w))
        fill = bytes(color) * max(0, right-left)
        for row in range(max(0, int(y)), min(HEIGHT, int(y+h))):
            off = (row * WIDTH + left) * 3
            self.pixels[off:off+len(fill)] = fill

    def line(self, x1, y1, x2, y2, color=INK, width=1):
        length = max(abs(x2-x1), abs(y2-y1))
        steps = max(1, int(length * 1.5))
        for i in range(steps + 1):
            t = i / steps
            x, y = x1 + (x2-x1)*t, y1 + (y2-y1)*t
            radius = max(0.5, width/2)
            for py in range(math.floor(y-radius), math.ceil(y+radius)+1):
                for px in range(math.floor(x-radius), math.ceil(x+radius)+1):
                    a = max(0.0, min(1.0, radius + 0.5 - math.hypot(px-x, py-y)))
                    if a:
                        self.pixel(px, py, color, int(a*255))

    def path(self, points, color=INK, width=1, close=False):
        for a, b in zip(points, points[1:]):
            self.line(*a, *b, color, width)
        if close and points:
            self.line(*points[-1], *points[0], color, width)

    def polygon(self, pts, fill=PARCHMENT, outline=None, width=1):
        if not pts:
            return
        low = max(0, math.floor(min(y for x, y in pts)))
        high = min(HEIGHT, math.ceil(max(y for x, y in pts)))
        for row in range(low, high):
            y = row + 0.5
            xs = []
            for (ax, ay), (bx, by) in zip(pts, pts[1:]+pts[:1]):
                if min(ay, by) <= y < max(ay, by):
                    xs.append(ax + (y-ay)*(bx-ax)/(by-ay))
            xs.sort()
            for i in range(0, len(xs)-1, 2):
                self.rect(math.ceil(xs[i]-0.5), row, math.ceil(xs[i+1]-0.5)-math.ceil(xs[i]-0.5), 1, fill)
        if outline:
            self.path(pts, outline, width, True)

    def ellipse(self, x, y, rx, ry, fill=None, outline=INK, width=1):
        pts = [(x+rx*math.cos(i*math.pi/40), y+ry*math.sin(i*math.pi/40)) for i in range(80)]
        if fill:
            self.polygon(pts, fill)
        if outline:
            self.path(pts, outline, width, True)

    def text(self, text, x, y, size=16, face='r', color=INK, align='left', max_width=None, tag=''):
        # y is the top of the font's em box; baseline is fixed across a line.
        font = self.faces[face]
        w = font.width(text, size)
        if max_width is not None and w > max_width + 0.1:
            raise ValueError(f'Text overflow {tag!r}: {text!r} {w:.2f}>{max_width}')
        if align == 'center':
            x -= w / 2
        elif align == 'right':
            x -= w
        baseline = y + size * 0.83
        left = x
        ink_boxes = []
        for char in text:
            ox, oy, mw, mh, mask = font.mask(char, size)
            gx, gy = round(x) + ox, round(baseline) + oy
            if mw and mh:
                ink_boxes.append((gx+1,gy+1,gx+mw-1,gy+mh-1))
            for yy in range(mh):
                for xx in range(mw):
                    a = mask[yy*mw+xx]
                    if a:
                        self.pixel(gx+xx, gy+yy, color, a)
            x += font.advance(char, size)
        box = [min(b[0] for b in ink_boxes), min(b[1] for b in ink_boxes),
               max(b[2] for b in ink_boxes), max(b[3] for b in ink_boxes)] if ink_boxes else [left,y,left,y]
        TEXT_LOG.append({'text':text, 'x':round(left,2), 'y':y, 'size':size, 'width':round(w,2), 'tag':tag, 'ink_box':box})
        return w

    def wrap(self, text, x, y, width, size=13, leading=None, face='r', color=INK, max_lines=None, tag=''):
        leading = leading or size * 1.17
        words, lines, current = text.split(), [], ''
        for word in words:
            trial = (current + ' ' + word).strip()
            if current and self.faces[face].width(trial, size) > width:
                lines.append(current)
                current = word
            else:
                current = trial
        if current:
            lines.append(current)
        if max_lines is not None and len(lines) > max_lines:
            raise ValueError(f'Too many lines for {tag}: {lines}')
        for i, line in enumerate(lines):
            self.text(line, x, y+i*leading, size, face, color, max_width=width, tag=tag)
        return y + len(lines)*leading

    def badge(self, number, x, y, radius=9, color=BURGUNDY):
        self.ellipse(x, y, radius, radius, IVORY, color, 1.2)
        self.text(f'{number:02d}', x, y-5.6, 11, 'b', color, 'center')

    def png(self, path):
        def chunk(name, payload):
            return struct.pack('>I', len(payload)) + name + payload + struct.pack('>I', zlib.crc32(name+payload) & 0xffffffff)
        raw = b''.join(b'\0'+self.pixels[y*WIDTH*3:(y+1)*WIDTH*3] for y in range(HEIGHT))
        data = b'\x89PNG\r\n\x1a\n'
        data += chunk(b'IHDR', struct.pack('>IIBBBBB', WIDTH, HEIGHT, 8, 2, 0, 0, 0))
        data += chunk(b'IDAT', zlib.compress(raw, 9))
        data += chunk(b'IEND', b'')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return len(data)


def vignette(p, kind, x, y, w, h):
    """Twelve editorial engravings, never passed off as documentary photographs."""
    ART_LOG.append({'kind':kind, 'x':x, 'y':y, 'w':w, 'h':h})
    def pt(a, b):
        return (x+a*w/100, y+b*h/100)
    def line(a, b, c, d, color=INK, width=1):
        p.line(*pt(a,b), *pt(c,d), color, width)
    def poly(points, fill=PARCHMENT, outline=INK):
        p.polygon([pt(a,b) for a,b in points], fill, outline, 0.8)
    def oval(a,b,rx,ry,fill=None,outline=INK):
        p.ellipse(*pt(a,b),rx*w/100,ry*h/100,fill,outline,0.8)
    def hatch(a,b,c,d,step=5):
        for yy in range(b,d,step):
            line(a,yy,c,yy-2,SEPIA,0.55)
    if kind == 'mall':
        # Schematic damaged shopfront: no weapon, exact architecture or bodies.
        poly([(4,84),(4,25),(44,25),(49,33),(55,22),(63,29),(95,29),(95,84)])
        for a in range(10,92,15):
            poly([(a,39),(a+10,39),(a+10,76),(a,76)], IVORY)
            line(a,57,a+10,57,SEPIA,0.7)
        line(2,84,98,84,INK,1.3)
        hatch(7,30,40,38,3)
        line(47,31,42,44);line(42,44,51,51);line(51,51,48,68)
        for a,b in [(9,91),(24,87),(36,94),(62,88),(80,94),(91,88)]:
            poly([(a,b),(a+5,b-4),(a+8,b+1)],SEPIA,None)
        for i in range(5):
            p.path([pt(58+i*5,24),pt(55+i*5,17),pt(60+i*4,10),pt(57+i*5,3)],SEPIA,0.7)
    elif kind == 'flood':
        for a,b in [(4,72),(39,65),(66,78)]:
            poly([(a,b),(a+17,b-40),(a+35,b)],PARCHMENT)
            line(a+17,b-40,a+19,b);line(a+19,b,a+25,b-18)
        for yy in [78,86,94]:
            for a in range(0,95,19):
                p.path([pt(a,yy),pt(a+6,yy-2),pt(a+12,yy),pt(a+18,yy-2)],BLUE,0.9)
        for a in range(8,100,13):line(a,4,a-5,22,BLUE,0.7)
    elif kind == 'ocean':
        oval(49,45,26,40,PARCHMENT,SEPIA)
        for lat in [25,45,65]:line(26,lat,72,lat,SEPIA,0.6)
        p.ellipse(*pt(49,45),12*w/100,40*h/100,None,SEPIA,0.6)
        poly([(23,40),(36,37),(48,43),(60,40),(74,46),(72,54),(57,49),(43,52),(31,46)],BURGUNDY,None)
        for a in [7,80]:
            oval(a,34,3,18,None,SEPIA);line(a,14,a,48,BURGUNDY,1.5)
            oval(a,53,5,8,BURGUNDY,None)
        for a in range(24,75,10):line(a,92,a+7,88,BLUE,0.8)
    elif kind == 'seats':
        # One third of a symbolic 3x9 chamber; not a numerical seat chart.
        for row in range(3):
            for col in range(9):
                a,b=7+col*10,20+row*23
                fill=BURGUNDY if col<3 else PARCHMENT
                poly([(a,b),(a+6,b),(a+6,b+13),(a,b+13)],fill)
        p.text('33%',x+w-2,y+h-22,23,'b',BURGUNDY,'right')
    elif kind == 'hearing':
        poly([(9,79),(9,69),(93,69),(93,79)],PARCHMENT)
        poly([(40,22),(67,22),(67,60),(40,60)],PARCHMENT)
        for a in range(44,65,6):line(a,15,a,22);line(a,60,a,66)
        for b in range(27,60,8):line(34,b,40,b);line(67,b,73,b)
        poly([(47,31),(61,31),(61,52),(47,52)],IVORY)
        line(23,69,28,46,INK,1.3);oval(30,42,5,7,SEPIA)
        line(78,69,82,46,INK,1.3);oval(84,42,5,7,SEPIA)
        hatch(12,83,90,94,5)
    elif kind == 'train':
        poly([(5,72),(5,40),(70,40),(80,47),(92,47),(96,59),(96,72)],FOREST)
        for a in range(11,67,12):poly([(a,48),(a+7,48),(a+7,59),(a,59)],IVORY)
        poly([(82,51),(91,51),(93,60),(82,60)],IVORY)
        for a in [19,39,65,84]:oval(a,75,5,8,INK,None)
        line(2,84,99,84);line(2,90,99,90,SEPIA,0.7)
        for a in range(4,99,8):line(a,82,a-3,94,SEPIA,0.6)
        line(16,33,70,33,SEPIA,0.8);line(22,26,62,26,SEPIA,0.7)
    elif kind == 'charter':
        poly([(30,8),(71,8),(82,23),(82,90),(30,90)],IVORY)
        poly([(71,8),(71,24),(82,24)],PARCHMENT)
        for b in range(33,80,9):line(40,b,72,b,SEPIA,0.7)
        oval(41,84,6,10,MUSTARD,INK)
        line(12,79,26,15,SEPIA,2);poly([(10,87),(12,76),(17,78)],INK)
    elif kind == 'certificate':
        poly([(16,6),(83,6),(83,91),(16,91)],IVORY)
        for b in [22,35,48,61]:line(29,b,69,b,SEPIA,0.6)
        oval(64,76,10,12,MUSTARD,SEPIA)
        line(13,96,89,96,SEPIA,0.6)
    elif kind == 'gavel':
        poly([(18,34),(30,16),(58,41),(47,57)],SEPIA)
        line(43,48,76,82,INK,4)
        poly([(8,86),(68,86),(74,96),(4,96)],PARCHMENT)
        for a in [29,34,39]:line(a,27,a+19,44,IVORY,0.7)
    elif kind == 'crystal':
        poly([(19,81),(11,44),(33,12),(49,28),(55,80)],PARCHMENT)
        poly([(43,84),(53,35),(75,14),(90,55),(79,87)],MUSTARD)
        line(33,12,31,78,SEPIA,0.8);line(11,44,31,49);line(31,49,49,28)
        line(75,14,70,83,SEPIA,0.8);line(53,35,70,44);line(70,44,90,55)
    elif kind == 'mine':
        poly([(0,84),(24,20),(42,57),(60,11),(99,84)],PARCHMENT)
        for b in [48,61,74]:line(45,b,76+(b-48)/3,b,SEPIA,0.7)
        line(5,91,96,91,SEPIA,0.7)
        poly([(23,74),(32,59),(41,74)],SEPIA)
        line(32,59,32,88);line(26,87,39,87)
    elif kind == 'flyby':
        oval(29,56,22,35,PARCHMENT,BLUE)
        p.path([pt(5,37),pt(15,13),pt(49,6),pt(83,23),pt(97,50)],SEPIA,0.8)
        poly([(62,26),(73,34),(68,46),(58,38)],IVORY)
        poly([(45,17),(58,25),(52,41),(39,33)],BLUE)
        poly([(78,36),(91,44),(85,60),(72,52)],BLUE)
        line(51,31,81,46,INK,0.8)
        line(68,29,72,17,SEPIA,0.7)
    else:
        raise ValueError('Unknown engraving: '+kind)


# Original simplified coastlines in longitude/latitude. No political borders.
COASTS = [
    [(-168,71),(-154,70),(-144,70),(-132,71),(-125,68),(-113,69),(-103,73),(-91,72),(-81,67),(-70,62),(-62,59),(-55,52),(-62,47),(-68,46),(-73,43),(-79,35),(-81,26),(-85,30),(-90,29),(-95,25),(-97,21),(-89,20),(-87,16),(-83,10),(-78,8),(-77,10),(-83,17),(-91,18),(-97,24),(-105,24),(-111,30),(-117,32),(-124,41),(-126,50),(-134,56),(-141,60),(-153,59),(-164,55),(-169,61),(-168,71)],
    [(-53,60),(-44,60),(-35,66),(-24,73),(-23,80),(-41,83),(-56,78),(-62,70)],
    [(-81,12),(-72,12),(-67,10),(-60,7),(-51,4),(-48,-2),(-35,-6),(-35,-15),(-40,-22),(-46,-26),(-50,-32),(-54,-37),(-61,-40),(-66,-49),(-68,-55),(-74,-51),(-75,-41),(-73,-30),(-71,-18),(-77,-8),(-80,0)],
    [(-11,36),(-9,43),(-2,44),(0,49),(5,52),(8,56),(7,62),(16,70),(27,71),(31,66),(28,60),(38,59),(44,65),(55,68),(69,72),(88,76),(107,73),(124,74),(143,69),(163,69),(179,65),(173,58),(162,60),(158,53),(150,47),(141,47),(136,42),(131,42),(130,35),(122,31),(121,23),(116,22),(109,18),(108,11),(104,8),(104,1),(100,3),(98,12),(94,17),(91,22),(86,21),(82,16),(77,8),(73,15),(69,23),(62,25),(56,27),(51,27),(49,18),(44,13),(39,17),(36,28),(34,32),(30,36),(26,39),(24,35),(22,37),(19,41),(16,40),(15,37),(12,40),(9,44),(5,43),(3,39),(-1,37)],
    [(-17,21),(-16,28),(-8,35),(3,37),(12,33),(23,32),(32,31),(35,24),(35,17),(43,12),(51,12),(46,4),(41,-3),(40,-12),(35,-20),(32,-27),(26,-34),(18,-35),(12,-26),(11,-17),(8,-5),(1,4),(-7,5),(-15,11)],
    [(47,-13),(50,-16),(49,-22),(45,-26),(43,-23),(44,-17)],
    [(113,-22),(114,-29),(116,-34),(126,-35),(132,-32),(138,-35),(146,-39),(151,-34),(154,-26),(150,-20),(145,-15),(142,-11),(137,-13),(132,-12),(129,-15),(123,-15),(120,-19)],
    [(166,-34),(174,-38),(178,-38),(177,-42),(171,-46),(167,-47),(167,-44),(172,-40)],
    [(130,32),(134,34),(137,36),(140,41),(142,43),(145,44),(143,40),(140,36),(135,33)],
    [(-8,50),(-6,54),(-7,58),(-3,59),(0,53),(-1,51)],
    [(-24,64),(-21,67),(-14,66),(-14,64)],
    [(95,5),(102,1),(106,-5),(103,-6),(99,-2)],
    [(106,-6),(114,-7),(116,-9),(109,-8)],
    [(109,7),(117,7),(119,2),(116,-4),(110,-3)],
    [(130,-2),(141,-3),(150,-7),(148,-10),(139,-8),(132,-5)],
    [(120,18),(123,15),(125,8),(122,6),(119,10)],
    [(-85,23),(-78,23),(-74,20),(-80,20)],
]


def world_map(p):
    # Reference-led, almost edge-to-edge cartography; no news copy is changed.
    x,y,w,h = 24,203,976,302
    p.rect(x,y,w,h,(237,227,202))
    def project(lon, lat):
        squeeze = 0.87 + 0.13*math.cos(math.radians(lat))
        return (x+w/2+lon/180*(w/2-9)*squeeze, y+(82-lat)/143*(h-12)+3)
    for lat in [-40,0,40,70]:
        p.path([project(lon,lat) for lon in range(-180,181,6)],(204,192,166),0.65)
    for lon in range(-150,180,30):
        p.path([project(lon,lat) for lat in range(-60,83,4)],(204,192,166),0.65)
    for i, coast in enumerate(COASTS):
        p.polygon([project(*v) for v in coast],(212,211,179) if i%3 else (218,207,176),SEPIA,0.8)
    for lon,lat in [(-118,43),(-108,48),(-104,39),(-73,-15),(-69,-26),(12,21),(19,15),(25,-14),(71,40),(86,36),(101,45),(122,52),(134,-25)]:
        a,b=project(lon,lat)
        p.path([(a-4,b+3),(a,b-3),(a+5,b+3)],SEPIA,0.6)
        p.line(a,b-3,a+1,b+3,SEPIA,0.5)
    p.text('PACIFIC',120,411,10,'r',BLUE,'center')
    p.text('ATLANTIC',433,401,10,'r',BLUE,'center')
    p.text('INDIAN OCEAN',735,424,10,'r',BLUE,'center')
    # Derive every printed key from actual locations, not hand-typed story IDs.
    locations={1:'UKRAINE',2:'INDIA',3:'WMO / CLIMATE',4:'U.S. / TECHNOLOGY',
               5:'ETHIOPIA',6:'CHINA / NORTH KOREA',7:'GAZA'}
    locations.update({entry[0]:entry[1] for entry in DISPATCHES})
    specs=[
        ('AMERICAS',('U.S. / TECHNOLOGY','CANADA','BRAZIL','ARGENTINA','VENEZUELA','U.S. HEALTH'),-104,48,208,228),
        ('EUROPE',('UKRAINE','DENMARK / FRANCE','EUROZONE','SPAIN'),10,52,480,225),
        ('AFRICA',('ETHIOPIA','SOUTH AFRICA','EGYPT'),21,-4,522,459),
        ('ASIA',('INDIA','CHINA / NORTH KOREA','NEPAL','SOUTH KOREA','MALAYSIA','INDONESIA','CHINA'),103,37,836,232),
        ('MIDEAST',('GAZA','GAZA / DIPLOMACY','SAUDI ARABIA','SYRIA / SAUDI ARABIA','ISRAEL'),42,28,681,352),
        ('OCEANIA',('AUSTRALIA',),135,-26,894,462),
    ]
    def format_ids(numbers):
        parts=[];i=0
        while i<len(numbers):
            j=i
            while j+1<len(numbers) and numbers[j+1]==numbers[j]+1:j+=1
            if j-i>=2:parts.append(f'{numbers[i]:02d}-{numbers[j]:02d}')
            else:parts.extend(f'{n:02d}' for n in numbers[i:j+1])
            i=j+1
        return ' / '.join(parts)
    for region,allowed,lon,lat,lx,ly in specs:
        numbers=sorted(n for n,location in locations.items() if location in allowed)
        MAP_KEY_LOG.append({'region':region,'stories':numbers,'locations':[locations[n] for n in numbers]})
        label=region+' '+format_ids(numbers)
        a,b=project(lon,lat)
        p.line(a,b,lx,ly+5,SEPIA,0.55)
        tw=p.faces['b'].width(label,9.5)
        p.rect(lx-tw/2-3,ly-1,tw+6,13,(237,227,202))
        p.text(label,lx,ly,9.5,'b',INK,'center',tag='map-key-'+region)
    pins=[(1,30.5,50.5,-10,-17),(2,77.2,28.6,-5,14),(3,-143,0,0,7),
          (4,-77,39,0,-2),(5,38.7,9,-5,8),(6,117.2,39.1,16,14)]
    for number,lon,lat,dx,dy in pins:
        a,b=project(lon,lat)
        p.ellipse(a,b,2,2,BURGUNDY,None)
        p.line(a,b,a+dx,b+dy,BURGUNDY,0.7)
        p.badge(number,a+dx,b+dy,8)
    cx,cy=60,459
    p.path([(cx,cy-16),(cx+4,cy),(cx,cy+12),(cx-4,cy)],SEPIA,0.7,True)
    p.path([(cx-11,cy),(cx+11,cy)],SEPIA,0.7)
    p.text('N',cx,cy-27,9,'b',SEPIA,'center')
    p.line(32,485,992,485,SEPIA,0.8)
    p.text('THE DAY, MAPPED',32,490,10,'b',SEPIA)
    p.text('Numbered stories below  /  Coastlines simplified; no borders implied',512,490,9.5,'r',SEPIA,'center')
    global_ids=sorted(n for n,location in locations.items() if location in ('WMO / CLIMATE','CURRENCIES','UNITED NATIONS','SPACE / NASA'))
    MAP_KEY_LOG.append({'region':'GLOBAL','stories':global_ids,'locations':[locations[n] for n in global_ids]})
    p.text('GLOBAL '+' / '.join(f'{n:02d}' for n in global_ids),992,490,9.5,'b',INK,'right',tag='map-key-GLOBAL')
    keyed=[number for item in MAP_KEY_LOG for number in item['stories']]
    if sorted(keyed)!=list(range(1,31)):
        raise ValueError('Every story must have one, and only one, regional/global key.')


# Print-ready editorial copy. All date qualifications are in the ledger.
DISPATCHES = [
    # Americas: first three are secondary articles; final three are short briefs.
    (13,'CANADA','Carney resets climate plan','Says Canada will miss its earlier emissions targets.',None),
    (14,'BRAZIL','Factory output slips 0.2%','October figures released today; a monthly decline.',None),
    (15,'ARGENTINA','Copper project approved','BHP and Lundin back $8.7bn first-stage investment.','mine'),
    (16,'VENEZUELA','UN puts recovery at $21.95bn','New estimate for rebuilding after June earthquakes.',None),
    (22,'U.S. HEALTH','One in three skipped care','New Gallup poll: cost kept households from treatment.',None),
    (27,'CURRENCIES','Dollar hits 21-month high','Thursday trading reflects bets on U.S. rate rises.',None),
    # Europe, Africa and international institutions.
    (8,'DENMARK / FRANCE','Nuclear cooperation pact','Leaders agree a framework on nuclear deterrence.',None),
    (17,'SOUTH AFRICA','Coalition choice falls to DA','Ramaphosa awaits partner\'s decision on staying.',None),
    (18,'EGYPT','Non-oil downturn deepens','November PMI falls to 46.4 in today\'s survey.',None),
    (20,'EUROZONE','Services growth stays weak','November PMI: 51.4; demand remains sluggish.',None),
    (30,'SPAIN','Bird-flu restrictions start','Outdoor poultry curbs in high-risk areas.',None),
    (28,'UNITED NATIONS','Disability rights in focus','Today\'s observance highlights the CRPD at 20.',None),
    # South, East and Southeast Asia, and Oceania.
    (9,'NEPAL','Missing declared dead','Legal move for victims of August floods.','certificate'),
    (10,'SOUTH KOREA','Kim Keon Hee: 5 years','Ex-first lady\'s gift-case prison term upheld.','gavel'),
    (11,'MALAYSIA','Muhyiddin acquitted','Sedition case ends after royal pardon, lawyer says.',None),
    (12,'INDONESIA','Rare-earth find announced','Prabowo claims deposits worth over $200bn.','crystal'),
    (19,'CHINA','Services grow; jobs shrink','November survey released today shows mixed signals.',None),
    (21,'AUSTRALIA','Shares rise a sixth day','ASX 200 closes 0.6% higher; miners and banks lead.',None),
    # Middle East and space: five dispatches, plus the separately placed Gaza flood item.
    (23,'GAZA / DIPLOMACY','Force could deploy soon','U.S. general: 500 troops possible within 60 days.',None),
    (24,'SAUDI ARABIA','Riyadh: four reported hurt','Officials blame intercepted missile debris.',None),
    (25,'SYRIA / SAUDI ARABIA','Syrian naval chief killed','Officials cite a Houthi strike during an exercise.',None),
    (26,'ISRAEL','Eisenkot wins fresh backing','Bennett allies break ranks to revive coalition bid.',None),
    (29,'SPACE / NASA','Europa Clipper Earth flyby','Planned today at 20:14 UTC, en route to Jupiter.','flyby'),
]


def major(p, number, location, lines, summary, source, art, x):
    # Six lead columns replace the map-flanking sidebars without dropping copy.
    w=146
    p.badge(number,x+8,520,8)
    p.text(location,x+22,513,9.5,'b',BURGUNDY,max_width=w-22,tag=f'major-{number}-location')
    if number==7:
        vignette(p,art,x,583,w,23)
    elif number==5:
        vignette(p,art,x+101,558,45,44)
    elif number==3:
        vignette(p,art,x+109,535,37,43)
    else:
        vignette(p,art,x+99,535,47,43)
    for i,line in enumerate(lines):
        p.text(line,x,534+i*22,22,'b',max_width=w,tag=f'major-{number}-headline')
    p.wrap(summary,x,608,w,12.5,13,max_lines=4,tag=f'major-{number}-summary')
    if source:
        p.text(source,x,663,9.5,'r',SEPIA,max_width=w,tag=f'major-{number}-source')


def dispatch(p, entry, x, y, row, col):
    number,location,headline,summary,art=entry
    w=224
    size=16 if row<3 else 15
    p.text(f'{number:02d}',x,y+1,12,'b',BURGUNDY,tag=f'dispatch-{number}-number')
    p.text(headline,x+21,y,size,'b',max_width=w-21,tag=f'dispatch-{number}-headline')
    body_width=w-40 if art and number != 29 else w
    copy = location + ': ' + summary
    p.wrap(copy,x,y+16,body_width,11.5,13,max_lines=2,tag=f'dispatch-{number}-summary')
    if number == 29:
        # Use the spare final cell for a readable scientific engraving.
        vignette(p,art,x+39,y+43,147,39)
    elif art:
        vignette(p,art,x+w-36,y+17,34,24)
    if number != 29:
        p.line(x,y+42,x+w,y+42,PALE_INK,0.5)


def draw():
    p=Page()
    # The supplied 1950 reference uses a ruled, black-bordered masthead banner.
    p.text('VOL. I  /  No. 003',32,7,10,'r',SEPIA)
    p.text('AN ILLUSTRATED RECORD OF THE DAY',992,7,10,'r',SEPIA,'right')
    p.path([(24,23),(1000,23),(1000,88),(24,88)],INK,1.8,True)
    p.text('THE WORLD NEWS',512,20,70,'b',INK,'center',max_width=960,tag='masthead')
    p.text('THURSDAY, DECEMBER 3, 2026',512,95,18,'b',BURGUNDY,'center',tag='date')
    p.text('GLOBAL INTERNATIONAL EDITION',32,98,10.5,'r',INK)
    p.text('30 DISPATCHES  /  ONE DAY',992,98,10.5,'r',INK,'right')
    p.line(31,119,993,119,INK,1)
    vignette(p,'mall',33,130,168,57)
    p.text('RUSSIAN STRIKE HITS KYIV MALL',225,125,40,'b',INK,max_width=768,tag='lead')
    p.text('01  UKRAINE',225,166,11,'b',BURGUNDY)
    p.text('Four killed at a shopping centre, officials say, as new daytime attacks hit the capital.',225,182,15,'r',INK,max_width=768,tag='lead-summary')
    p.text('TODAY IN KYIV',33,192,10,'b',SEPIA)
    p.text('AP / Reuters',201,192,9.5,'r',SEPIA,'right')
    world_map(p)
    p.line(24,507,1000,507,INK,1.3)
    major(p,7,'GAZA',['Floods engulf','tent camps'],'Authorities report a child drowned; families seek dry shelter.','','flood',32)
    major(p,2,'INDIA',["Women's",'quota','bills pass'],'Parliament clears 33% reservation, linked to redrawn seats in 2029.','Indian Express / The Week','seats',194)
    major(p,4,'U.S. / TECHNOLOGY',['Huang','faces','Senate'],'Nvidia chief questioned on restricted AI chips reaching China.','NPR / Associated Press','hearing',356)
    major(p,6,'CHINA / NORTH KOREA',['Kim ends','China','state visit'],'Visit concludes after Xi talks and a tour of Tianjin.','Reuters / Bloomberg','train',518)
    major(p,5,'ETHIOPIA',['Presidency','plan wins','approval'],'Lawmakers approve replacing the parliamentary system.','Reuters / AFP / Bloomberg','charter',680)
    major(p,3,'WMO / CLIMATE',['El Niño','to last into','2027'],'New outlook: conditions almost certain through March; heat and rainfall risks persist.','WMO / AP / Reuters','ocean',842)
    for xx in [186,348,510,672,834]:p.line(xx,513,xx,670,PALE_INK,0.8)
    p.line(31,675,993,675,INK,1.5)
    p.text('THE INTERNATIONAL DISPATCH',512,680,15,'b',INK,'center',tag='dispatch-section')
    p.line(31,700,993,700,INK,0.8)
    groups=[('AMERICAS',0,6),('EUROPE, AFRICA & U.N.',6,12),('ASIA-PACIFIC',12,18),('MIDDLE EAST & SPACE',18,23)]
    for col,(title,start,end) in enumerate(groups):
        x=32+244*col
        p.text(title,x,706,12,'b',SEPIA,max_width=224,tag=f'column-{col}-header')
        for row,entry in enumerate(DISPATCHES[start:end]):
            dispatch(p,entry,x,725+row*43,row,col)
    for xx in [266,510,754]:p.line(xx,705,xx,979,PALE_INK,0.8)
    p.line(31,982,993,982,INK,1.7)
    p.text('THE WORLD IN ONE DAY — DECEMBER 3, 2026',512,990,13,'b',INK,'center',tag='footer')
    p.text('Original editorial engravings',32,1008,8.5,'r',SEPIA)
    p.text('Sources and date notes in NEWS_RESEARCH.md',992,1008,8.5,'r',SEPIA,'right')
    out=Path(os.environ.get('MAKEFUN_OUTPUT_DIR','/output'))
    length=p.png(out/'entry.png')
    if length>1048576:
        raise ValueError('Image exceeds the one-MiB gate.')
    if os.environ.get('MAKEFUN_LAYOUT_AUDIT'):
        (out/'layout-audit.json').write_text(json.dumps({'text':TEXT_LOG,'illustrations':ART_LOG,'map_keys':MAP_KEY_LOG,'map_bounds':[24,203,976,302]},indent=2))
    print(f'Wrote {out / "entry.png"}: {WIDTH}x{HEIGHT}, {length} bytes; {len(DISPATCHES)+7} stories; {len(ART_LOG)} engravings.')


if __name__ == '__main__':
    draw()
