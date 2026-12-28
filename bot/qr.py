"""Un código QR en la terminal, sin instalar nada: bytes, corrección L, versiones 1 a 10 (hasta 271 caracteres)."""

# Por versión: (bytes de corrección por bloque, [bytes de datos de cada bloque])
BLOQUES = {1: (7, [19]), 2: (10, [34]), 3: (15, [55]), 4: (20, [80]), 5: (26, [108]), 6: (18, [68, 68]), 7: (20, [78, 78]),
           8: (24, [97, 97]), 9: (30, [116, 116]), 10: (18, [68, 68, 69, 69])}
GUIAS = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
MASCARAS = [lambda f, c: (f + c) % 2, lambda f, c: f % 2, lambda f, c: c % 3, lambda f, c: (f + c) % 3,
            lambda f, c: (f // 2 + c // 3) % 2, lambda f, c: f * c % 2 + f * c % 3,
            lambda f, c: (f * c % 2 + f * c % 3) % 2, lambda f, c: ((f + c) % 2 + f * c % 3) % 2]


def por(a, b):
    """Producto en GF(256) con el polinomio 0x11D."""
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = a << 1 ^ (0x11D if a & 0x80 else 0)
        b >>= 1
    return r


def correccion(datos, n):
    generador, raiz = [1], 1
    for _ in range(n):
        generador = [a ^ por(b, raiz) for a, b in zip(generador + [0], [0] + generador)]
        raiz = por(raiz, 2)
    resto = [0] * n
    for d in datos:
        f = d ^ resto[0]
        resto = [a ^ por(f, g) for a, g in zip(resto[1:] + [0], generador[1:])]
    return resto


def bch(valor, polinomio, bits):
    r = valor << bits
    while r.bit_length() > bits:
        r ^= polinomio << (r.bit_length() - polinomio.bit_length())
    return valor << bits | r


def castigo(m):
    """Lo mal que se leería: tiradas largas, cuadros de 2x2, falsas esquinas y desequilibrio."""
    n, total = len(m), 0
    for lineas in (m, list(zip(*m))):
        for x in lineas:
            t = "".join(map(str, x))
            total += 40 * (t.count("00001011101") + t.count("10111010000"))
            for clave in "01":
                total += sum(len(r) - 2 for r in t.replace("1" if clave == "0" else "0", " ").split() if len(r) >= 5)
    total += 3 * sum(m[f][c] == m[f][c + 1] == m[f + 1][c] == m[f + 1][c + 1] for f in range(n - 1) for c in range(n - 1))
    return total + 10 * int(abs(100 * sum(map(sum, m)) / n / n - 50) // 5)


def matriz(texto):
    datos = texto.encode()
    version = next(v for v in BLOQUES if len(datos) + (3 if v > 9 else 2) <= sum(BLOQUES[v][1]))
    n_corr, bloques = BLOQUES[version]
    cabe, bits = sum(bloques), "0100" + format(len(datos), "016b" if version > 9 else "08b") + "".join(format(x, "08b") for x in datos)
    bits += "0" * min(4, 8 * cabe - len(bits))
    bits += "0" * (-len(bits) % 8)
    todo = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    todo += [(0xEC, 0x11)[i % 2] for i in range(cabe - len(todo))]
    partes, i = [], 0
    for b in bloques:
        partes.append(todo[i:i + b])
        i += b
    corr = [correccion(p, n_corr) for p in partes]
    orden = [p[i] for i in range(max(bloques)) for p in partes if i < len(p)] + [p[i] for i in range(n_corr) for p in corr]
    mensaje = [b >> k & 1 for b in orden for k in range(7, -1, -1)]

    n = 17 + 4 * version
    fijo = [[None] * n for _ in range(n)]
    for f0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):  # las tres esquinas y su margen
        for f in range(-1, 8):
            for c in range(-1, 8):
                if 0 <= f0 + f < n and 0 <= c0 + c < n:
                    fijo[f0 + f][c0 + c] = int(max(abs(f - 3), abs(c - 3)) not in (2, 4))
    for f0 in GUIAS[version]:
        for c0 in GUIAS[version]:
            if fijo[f0][c0] is None:
                for f in range(-2, 3):
                    for c in range(-2, 3):
                        fijo[f0 + f][c0 + c] = int(max(abs(f), abs(c)) != 1)
    for i in range(8, n - 8):
        fijo[6][i] = fijo[i][6] = 1 - i % 2
    fijo[n - 8][8] = 1
    formato = [(8, i) if i < 6 else (8, i + 1) if i < 8 else (7, 8) if i == 8 else (14 - i, 8) for i in range(15)]
    copia = [(n - 1 - i, 8) if i < 7 else (8, n - 15 + i) for i in range(15)]
    for f, c in formato + copia:
        fijo[f][c] = 0
    if version > 6:
        for i in range(18):
            fijo[i // 3][n - 11 + i % 3] = fijo[n - 11 + i % 3][i // 3] = bch(version, 0x1F25, 12) >> i & 1

    libres, c, sube = [], n - 1, True
    while c > 0:
        c -= c == 6
        libres += [(f, x) for f in (range(n - 1, -1, -1) if sube else range(n)) for x in (c, c - 1) if fijo[f][x] is None]
        c, sube = c - 2, not sube
    mejores = []
    for k, tapa in enumerate(MASCARAS):
        m = [x[:] for x in fijo]
        for i, (f, x) in enumerate(libres):
            m[f][x] = (mensaje[i] if i < len(mensaje) else 0) ^ int(tapa(f, x) == 0)
        marca = bch(0b01000 | k, 0x537, 10) ^ 0x5412
        for i, (a, b) in enumerate(zip(formato, copia)):
            m[a[0]][a[1]] = m[b[0]][b[1]] = marca >> (14 - i) & 1
        m[n - 8][8] = 1
        mejores.append((castigo(m), k, m))
    return min(mejores)[2]


def dibujar(texto):
    """Para la terminal: dos filas por línea, blanco sobre negro, para que se lea también con el fondo claro."""
    m = matriz(texto)
    n = len(m) + 4
    m = [[0] * n] * 2 + [[0, 0] + f + [0, 0] for f in m] + [[0] * n] * 3
    return "\n".join("\x1b[97;40m" + "".join("█▀▄ "[2 * a + b] for a, b in zip(x, y)) + "\x1b[0m" for x, y in zip(m[::2], m[1::2]))
