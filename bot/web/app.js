"use strict";
// Todo el texto que llega del servidor se pone con textContent: el nombre de una moneda lo escribe un desconocido.

const COLOR = {cartera: "#f8f8f2", tendencia: "#8be9fd", nuevas: "#ff79c6", paciente: "#f1fa8c", amplio: "#bd93f9", otra: "#9aa4d0"};
const TITULO = {cartera: "Cartera", tendencia: "Tendencia", nuevas: "Nuevas", paciente: "Paciente", amplio: "Amplio"};
const MODO = {sin: "Sin IA", con: "Con IA"};
const AGENTE = {JEFE: "#bd93f9", SCOUT: "#8be9fd", FILTRO: "#ff79c6", ANALISTA: "#f1fa8c", RIESGO: "#ffb86c", IA: "#50fa7b",
  EJECUTOR: "#f8f8f2", SALIDAS: "#ffb86c", DIARIO: "#9aa4d0"};
const RANGOS = [["1 h", 3600], ["6 h", 21600], ["24 h", 86400], ["7 d", 604800], ["Todo", 0]];
const VISTAS = {
  cartera: ["Cartera", "M3 17l5-6 4 4 8-10M15 5h5v5"],
  operaciones: ["Operaciones", "M4 7h13l-3-3M20 17H7l3 3"],
  actividad: ["Actividad", "M4 6h16M4 12h16M4 18h9"],
  cambios: ["Cambios", "M7 8v8M7 8a2 2 0 100-4 2 2 0 000 4zm0 12a2 2 0 100-4 2 2 0 000 4zM17 9a2 2 0 100-4 2 2 0 000 4zm0 0c0 5-10 3-10 7"],
  cuenta: ["Cuenta", "M12 12a4 4 0 100-8 4 4 0 000 8zM5 20c1-4 4-5 7-5s6 1 7 5"]};

const app = document.getElementById("app");
const S = {vista: "cartera", modo: "sin", estrategia: "cartera", rango: 86400, ops: "ventas", reg: "todo", agente: "", busca: "",
  datos: null, abierto: new Set(), pintado: "", arrastrando: false};
try { Object.assign(S, JSON.parse(localStorage.getItem("vista") || "{}")); } catch { /* sin almacenamiento */ }
const recordar = () => { try { localStorage.setItem("vista", JSON.stringify({modo: S.modo, rango: S.rango})); } catch { /* da igual */ } };

// ---------------------------------------------------------------- piezas
function h(etiqueta, props, ...hijos) {
  const e = document.createElement(etiqueta);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "color") e.style.color = v;
    else if (k === "fondo") e.style.background = v;
    else if (k === "ancho") e.style.width = v;
    else e.setAttribute(k === "clase" ? "class" : k, v === true ? "" : v);
  }
  e.append(...hijos.flat().filter(x => x !== null && x !== undefined && x !== false));
  return e;
}
function s(etiqueta, props, ...hijos) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", etiqueta);
  for (const [k, v] of Object.entries(props || {})) e.setAttribute(k, v);
  e.append(...hijos);
  return e;
}
const icono = d => s("svg", {viewBox: "0 0 24 24", "aria-hidden": "true"}, s("path", {d}));

const cifra = (x, d = 2) => Math.abs(x).toLocaleString("es-ES", {minimumFractionDigits: d, maximumFractionDigits: d});
const signo = (x, d = 2) => Number(Math.abs(x).toFixed(d)) === 0 ? "" : x < 0 ? "\u2212" : "+";
const dolares = (x, conSigno) => (conSigno ? signo(x) : x < 0 ? "\u2212" : "") + cifra(x) + "\u00a0$";
const pct = x => signo(x, 1) + cifra(x, 1) + "\u00a0%";
const tono = (x, umbral = 0.005) => x > umbral ? "sube" : x < -umbral ? "baja" : "";
const hora = t => new Date(t * 1000).toLocaleTimeString("es-ES", {hour: "2-digit", minute: "2-digit"});
const fecha = t => new Date(t * 1000).toLocaleDateString("es-ES", {day: "numeric", month: "short"});
const cuando = t => new Date(t * 1000).toDateString() === new Date().toDateString() ? hora(t) : fecha(t) + ", " + hora(t);
function duracion(x) {
  x = Math.max(0, Math.floor(x));
  if (x < 60) return x + " s";
  if (x < 3600) return Math.floor(x / 60) + " min";
  if (x < 86400) return Math.floor(x / 3600) + " h " + Math.floor(x % 3600 / 60) + " min";
  return Math.floor(x / 86400) + " d " + Math.floor(x % 86400 / 3600) + " h";
}
const plural = (n, uno, varios) => n + " " + (n === 1 ? uno : varios);

// ---------------------------------------------------------------- hablar con el servidor
async function pedir(que, datos) {
  const r = await fetch("/api/" + que, datos === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(datos)});
  const x = await r.json().catch(() => ({error: "El servidor no responde bien."}));
  if (r.ok) return x;
  if (r.status === 401 && que !== "entrar") { S.datos = null; pantallaEntrada(); }
  throw Object.assign(new Error(x.error), {estado: r.status});
}
const consulta = x => Object.entries(x).map(([k, v]) => k + "=" + encodeURIComponent(v)).join("&");

// ---------------------------------------------------------------- entrar
function pantallaEntrada(aviso = "") {
  clearTimeout(S.reloj);
  let usuario = "";
  try { usuario = localStorage.getItem("usuario") || ""; } catch { /* sin almacenamiento */ }
  const nombre = h("input", {clase: "campo", autocomplete: "username", autocapitalize: "none", spellcheck: "false", required: true, value: usuario, maxlength: 60});
  const codigo = campoCodigo();
  const fallo = h("p", {clase: "aviso", role: "alert"}, aviso);
  const boton = h("button", {clase: "boton fuerte"}, "Entrar");
  const formulario = h("form", {onsubmit: async e => {
    e.preventDefault();
    if (boton.disabled) return;
    boton.disabled = true; fallo.textContent = "";
    try {
      await pedir("entrar", {usuario: nombre.value, codigo: codigo.value});
      try { localStorage.setItem("usuario", nombre.value); } catch { /* da igual */ }
      montar();
    } catch (x) {
      fallo.textContent = x.estado ? x.message : "No hay conexión con el servidor.";
      codigo.value = ""; codigo.focus();
    }
    boton.disabled = false;
  }}, h("label", {}, "Usuario", nombre), h("label", {}, "Código del Authenticator", codigo), boton);
  codigo.addEventListener("input", () => { if (/^\d{6}$/.test(codigo.value) && nombre.value) formulario.requestSubmit(); });
  app.replaceChildren(h("main", {clase: "entrada"}, h("img", {src: "/icono-192.png", alt: ""}), h("h1", {}, "Criptovigía"), formulario, fallo,
    h("p", {clase: "nota"}, "Cada entrada manda un aviso a tu correo.")));
  (usuario ? codigo : nombre).focus();
}
function campoCodigo() {
  const c = h("input", {clase: "campo codigo", inputmode: "numeric", autocomplete: "one-time-code", maxlength: 6, pattern: "[0-9]{6}", required: true, placeholder: "000000"});
  c.addEventListener("beforeinput", e => { if (e.data && /\D/.test(e.data) && !/^\s*\d{3}\s?\d{3}\s*$/.test(e.data)) e.preventDefault(); });
  return c;
}
function pantallaBloqueo(permiso) {
  history.replaceState(null, "", "/");
  const estado = h("p", {clase: "aviso", role: "alert"});
  const boton = h("button", {clase: "boton freno", onclick: async () => {
    boton.disabled = true;
    try {
      await pedir("bloquear", {permiso});
      app.replaceChildren(h("main", {clase: "entrada"}, h("h1", {}, "Web bloqueada"),
        h("p", {}, "Todas las sesiones están cerradas y nadie puede entrar. El bot sigue funcionando."),
        h("p", {clase: "nota"}, "Para volver a entrar, en el ordenador del bot: web.py alta, si crees que alguien tiene tu Authenticator, o web.py desbloquear, si no.")));
    } catch (e) { estado.textContent = e.message; boton.disabled = false; }
  }}, "Bloquear");
  app.replaceChildren(h("main", {clase: "entrada"}, h("h1", {}, "¿Bloquear la web?"),
    h("p", {}, "Cierra todas las sesiones y no deja entrar a nadie, tampoco a ti, hasta que lo quites en el ordenador del bot."),
    boton, h("button", {clase: "boton", onclick: () => location.reload()}, "No, he sido yo"), estado));
}

// ---------------------------------------------------------------- preguntas antes de cambiar algo
function preguntar({titulo, texto, accion, codigo, peligro, hacer}) {
  const campo = codigo ? campoCodigo() : null, fallo = h("p", {clase: "aviso", role: "alert"});
  const boton = h("button", {clase: "boton " + (peligro ? "freno" : "fuerte")}, accion);
  const d = h("dialog", {onclose: () => d.remove()}, h("form", {onsubmit: async e => {
    e.preventDefault();
    boton.disabled = true; fallo.textContent = "";
    try { await hacer(campo ? campo.value : undefined); d.close(); S.pintado = ""; refrescar(); }
    catch (x) { fallo.textContent = x.message; if (campo) { campo.value = ""; campo.focus(); } }
    boton.disabled = false;
  }}, h("h2", {}, titulo), h("p", {clase: "nota"}, texto), campo && h("label", {}, "Código del Authenticator", campo), fallo,
    h("div", {clase: "botones"}, h("button", {clase: "boton", type: "button", onclick: () => d.close()}, "Cancelar"), boton)));
  document.body.append(d);
  d.showModal();
}
const frenar = d => d.freno
  ? preguntar({titulo: "¿Quitar el freno?", texto: "El bot vuelve a comprar en las dos carteras.", accion: "Quitar el freno", codigo: true,
      hacer: codigo => pedir("freno", {puesto: false, codigo})})
  : preguntar({titulo: "¿Poner el freno?", texto: "Vende todo lo abierto en las dos carteras y no compra nada hasta que lo quites.", accion: "Poner el freno",
      peligro: true, hacer: () => pedir("freno", {puesto: true})});
const moverBot = d => preguntar(d.marcha
  ? {titulo: "¿Parar el bot?", texto: "Se paran las dos carteras. Siguen donde estaban al arrancarlo otra vez.", accion: "Parar el bot", codigo: true, peligro: true,
     hacer: codigo => pedir("bot", {puesto: false, codigo})}
  : {titulo: "¿Arrancar el bot?", texto: "Retoma las dos carteras donde estaban.", accion: "Arrancar el bot", codigo: true, hacer: codigo => pedir("bot", {puesto: true, codigo})});

// ---------------------------------------------------------------- armazón
function montar() {
  const barra = h("nav", {clase: "barra", "aria-label": "Secciones"}, Object.entries(VISTAS).map(([k, [nombre, d]]) =>
    h("button", {"data-vista": k, onclick: () => ir(k)}, icono(d), nombre)));
  S.cuerpo = h("main", {clase: "pagina"});
  app.replaceChildren(S.cuerpo, barra);
  ir(S.vista in VISTAS ? S.vista : "cartera");
}
function ir(vista) {
  S.vista = vista; S.pintado = ""; S.abierto.clear(); S.datos = null;
  for (const b of app.querySelectorAll(".barra button")) b.dataset.vista === vista ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current");
  S.cuerpo.replaceChildren(h("p", {clase: "vacio"}, "Leyendo…"));
  scrollTo(0, 0);
  refrescar();
}
async function refrescar() {
  clearTimeout(S.reloj);
  const vista = S.vista, turno = S.turno = (S.turno || 0) + 1;
  try {
    const estado = {modo: S.modo, estrategia: S.estrategia, rango: S.rango};
    const x = vista === "cambios" ? await pedir("cambios") : vista === "cuenta" ? {...await pedir("acceso"), bot: await pedir("estado?" + consulta(estado))}
      : vista === "actividad" ? {...await pedir("registro?" + consulta({modo: S.modo, vista: S.reg, agente: S.agente, busca: S.busca}))}
      : await pedir("estado?" + consulta(estado));
    if (turno !== S.turno || S.arrastrando) return;
    S.datos = x;
    const huella = vista + JSON.stringify({...x, ahora: 0, caduca: 0});
    if (huella !== S.pintado || vista === "cartera") { S.pintado = huella; PINTAR[vista](x); }
    S.sinRed = false;
  } catch (e) {
    if (e.estado === 401 || turno !== S.turno) return;
    if (!S.sinRed) { S.sinRed = true; S.pintado = ""; const f = h("p", {clase: "franja"}, h("b", {}, "Sin conexión con el servidor. "), "Lo sigo intentando."); S.cuerpo.prepend(f); }
  } finally {
    if (turno === S.turno && app.contains(S.cuerpo)) S.reloj = setTimeout(() => document.hidden || S.arrastrando ? (S.reloj = setTimeout(refrescar, 1500)) : refrescar(), vista === "cambios" ? 60000 : 5000);
  }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && S.cuerpo && app.contains(S.cuerpo)) refrescar(); });

const cabecera = d => {
  const retraso = d.hay ? d.ahora - d.ultima : 0, atascado = d.marcha && d.hay && retraso > 60 && !(d.modo === "con" && !d.hay_clave);
  return h("header", {clase: "cabecera"}, h("span", {clase: "punto " + (atascado ? "aviso" : d.marcha ? "sube" : "")}),
    h("b", {}, atascado ? "Sin datos nuevos" : d.marcha ? "En marcha" : "Parado"),
    d.hay && (atascado || !d.marcha) && "hace " + duracion(retraso), h("span", {clase: "pastilla"}, "Dinero ficticio"));
};
const modos = (saldos, cambiar) => h("div", {clase: "modos"}, Object.entries(MODO).map(([k, n]) =>
  h("button", {"aria-pressed": String(S.modo === k), onclick: () => { S.modo = k; S.pintado = ""; recordar(); cambiar(); }},
    n, saldos && h("span", {}, saldos[k] === null ? "\u2014" : dolares(saldos[k])))));
const fichas = (lista, elegida, elegir) => h("div", {clase: "fichas"}, lista.map(([n, v]) =>
  h("button", {"aria-pressed": String(v === elegida), onclick: () => elegir(v)}, n)));

// ---------------------------------------------------------------- cartera
const PINTAR = {};
PINTAR.cartera = d => {
  const izquierda = [cabecera(d), modos(d.saldos, refrescar)], derecha = [];
  if (!d.hay) {
    izquierda.push(h("p", {clase: "vacio"}, d.error ? "No puedo leer los datos del bot." : d.antigua ? "El bot que corre es de una versión anterior: páralo y arráncalo en Cuenta."
      : d.modo === "con" && !d.hay_clave ? "Falta la clave de OpenAI en el ordenador del bot. Por seguridad, desde aquí no se puede poner." : "Aún no hay datos."));
    return S.cuerpo.replaceChildren(h("div", {clase: "cartera"}, h("section", {}, izquierda)));
  }
  const todo = d.elegida === "cartera", una = d.estrategias.find(x => x.nombre === d.elegida);
  const valor = todo ? d.saldo : una.valor, cifraGrande = h("div", {clase: "cifra" + (todo ? "" : " media")}), debajo = h("div", {clase: "debajo"});
  const leyenda = h("div", {clase: "leyenda"});
  const poner = (v, texto, clase) => { cifraGrande.textContent = dolares(v, !todo); cifraGrande.className = "cifra" + (todo ? "" : " media " + tono(v)); debajo.textContent = texto; debajo.className = "debajo " + clase; };
  const normal = () => {
    if (todo) { const hoy = d.saldo - d.inicio_dia; poner(valor, pct(100 * (valor / d.capital - 1)) + " desde " + cifra(d.capital, 0) + "\u00a0$, hoy " + dolares(hoy, true), tono(valor - d.capital)); }
    else poner(valor, una.titulo + ": " + (una.ventas ? una.ganadas + " de " + plural(una.ventas, "ganada", "ganadas") : "sin ventas"), "");
    ponerLeyenda();
  };
  const ponerLeyenda = (a, b) => leyenda.replaceChildren(...!todo || !d.otra.length ? [] : [["cartera", MODO[d.modo], a], ["otra", MODO[d.modo === "con" ? "sin" : "con"], b]].map(([k, n, v]) =>
    h("span", {}, h("i", {fondo: COLOR[k]}), n + (v === undefined || v === null ? "" : " " + dolares(v)))));
  izquierda.push(h("div", {clase: "saldo"}, cifraGrande, debajo, !todo && h("button", {clase: "volver", onclick: () => elegir("cartera")}, "Volver a la cartera entera")),
    grafica(d, todo, (t, v, o) => { poner(v, cuando(t), ""); ponerLeyenda(v, o); }, normal), leyenda,
    fichas(RANGOS, S.rango, r => { S.rango = r; recordar(); refrescar(); }));
  normal();
  if (d.no_compra) izquierda.push(h("p", {clase: "franja"}, h("b", {}, "No compra: "), d.no_compra + "."));
  if (d.abiertas.length) izquierda.push(h("section", {clase: "bloque"}, h("h2", {}, "Abiertas ahora"), listaOperaciones(d.abiertas, true, d)));

  derecha.push(h("section", {clase: "bloque"}, h("h2", {}, "Estrategias"), h("ul", {clase: "lista"}, d.estrategias.map(x => h("li", {},
    h("button", {clase: "fila", "aria-pressed": String(x.nombre === d.elegida), onclick: () => elegir(x.nombre === d.elegida ? "cartera" : x.nombre)},
      h("span", {clase: "nombre"}, h("i", {fondo: COLOR[x.nombre]}), x.titulo), h("span", {clase: "valor " + tono(x.valor)}, dolares(x.valor, true)),
      h("span", {clase: "nota"}, x.apagada ? "solo observa" : x.abiertas ? plural(x.abiertas, "abierta", "abiertas") : "compra"),
      h("span", {clase: "nota"}, x.ventas ? x.ganadas + " de " + x.ventas + " ganadas" : "sin ventas")),
    x.nombre === d.elegida && h("p", {clase: "detalle"}, x.ayuda))))));
  const maximo = Math.max(1, ...d.motivos.map(x => x.cuantas));
  derecha.push(h("section", {clase: "bloque"}, h("h2", {}, d.modo === "con" ? "Lo que dice la IA" : "Nuevas, a los " + (d.etapa === "5min" ? "5 minutos" : "90 segundos")),
    h("p", {clase: "nota"}, "A la derecha, lo que habría dado de media comprarlas." + (d.gasto_ia ? " Hoy ha gastado " + dolares(d.gasto_ia[0]) + " de " + dolares(d.gasto_ia[1]) + "." : "")),
    d.motivos.map(x => h("div", {clase: "motivo"}, h("span", {}, x.motivo + " ", h("b", {}, x.cuantas.toLocaleString("es-ES"))),
      h("span", {clase: "tira" + (x.si ? " si" : "")}, h("i", {ancho: 100 * x.cuantas / maximo + "%"})),
      h("span", {clase: "media " + (x.media === null ? "nota" : tono(x.media, 0.05))}, x.media === null ? "\u2014" : pct(x.media))))));
  derecha.push(h("section", {clase: "bloque"}, h("h2", {}, "¿Funciona?"),
    h("p", {clase: "nota"}, frase(d.veredicto) + ". Peor caída, " + cifra(100 * d.caida, 1) + "\u00a0%. Costes pagados, " + dolares(d.costes) + ".")),
    h("section", {clase: "bloque"}, h("button", {clase: "boton " + (d.freno ? "fuerte" : "freno"), onclick: () => frenar(d)}, d.freno ? "Quitar el freno" : "Freno: vender todo y no comprar")));
  S.cuerpo.replaceChildren(h("div", {clase: "cartera"}, h("section", {}, izquierda), h("section", {clase: "lateral"}, derecha)));
};
const frase = x => x.charAt(0) + x.slice(1).replace(/^[A-ZÁÉÍÓÚÑ ]+/, y => y.toLowerCase());
const elegir = n => { S.estrategia = n; S.pintado = ""; if (S.vista === "cartera") scrollTo({top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"}); refrescar(); };

function grafica(d, todo, mirar, soltar) {
  const caja = h("div", {clase: "grafica"}), W = Math.round(Math.min(innerWidth, 680)), ancha = innerWidth >= 1000;
  const an = ancha ? Math.min(innerWidth, 1180) - 124 - 32 - 380 - 48 : W, al = ancha ? 330 : 230, izq = ancha ? 0 : 16, der = ancha ? 0 : 16, arr = 14, aba = 24;
  const curvas = [["otra", d.otra], [d.elegida, d.serie]].filter(x => x[1].length > 1);
  if (!curvas.length) { caja.append(h("p", {clase: "vacio"}, "La gráfica aparece cuando haya un par de datos.")); return caja; }
  const base = todo ? d.capital : 0, todos = curvas.flatMap(x => x[1]);
  const t0 = Math.min(...todos.map(q => q[0])), t1 = Math.max(...todos.map(q => q[0]), t0 + 60);
  let v0 = Math.min(base, ...todos.map(q => q[1])), v1 = Math.max(base, ...todos.map(q => q[1]));
  const aire = Math.max((v1 - v0) * 0.1, 0.5); v0 -= aire; v1 += aire;
  const x = t => izq + (t - t0) / (t1 - t0) * (an - izq - der), y = v => al - aba - (v - v0) / (v1 - v0) * (al - arr - aba);
  const svg = s("svg", {viewBox: `0 0 ${an} ${al}`, role: "img", "aria-label": (todo ? "Saldo" : "Resultado de " + TITULO[d.elegida]) + ", de " + cuando(t0) + " a " + cuando(t1)});
  const bruto = (v1 - v0) / 3, orden = 10 ** Math.floor(Math.log10(bruto)), paso = [1, 2, 5, 10].map(k => k * orden).find(k => k >= bruto) || 10 * orden;
  for (let v = Math.ceil(v0 / paso) * paso; v <= v1; v += paso) {
    svg.append(s("line", {x1: izq, x2: an - der, y1: y(v), y2: y(v), stroke: "#343746"}));
    svg.append(texto(an - der, y(v) - 5, (v < 0 ? "\u2212" : "") + cifra(v, paso < 1 ? 1 : 0) + " $", "end"));
  }
  svg.append(s("line", {x1: izq, x2: an - der, y1: y(base), y2: y(base), stroke: "#9aa4d0", "stroke-dasharray": "3 4"}));
  const dura = t1 - t0, tramos = [600, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800, 2592000].find(k => dura / k <= 4.5) || dura / 4;
  const desfase = new Date(t0 * 1000).getTimezoneOffset() * 60;
  for (let t = Math.ceil((t0 - desfase) / tramos) * tramos + desfase; t <= t1; t += tramos)
    if (x(t) > izq + 18 && x(t) < an - der - 18) svg.append(texto(x(t), al - 7, tramos >= 86400 ? fecha(t) : hora(t), "middle"));
  for (const [n, c] of curvas) {
    const salto = Math.max(900, 3 * dura / 320); let camino = "", antes = null;
    for (const [t, v] of c) { camino += (antes === null || t - antes > salto ? "M" : "L") + x(t).toFixed(1) + " " + y(v).toFixed(1); antes = t; }
    svg.append(s("path", {d: camino, fill: "none", stroke: COLOR[n], "stroke-width": n === "otra" ? 1.5 : 2, "stroke-linejoin": "round", "stroke-linecap": "round"}));
  }
  for (const [t, r] of d.marcas) if (t >= t0 && t <= t1)
    svg.append(s("circle", {cx: x(t), cy: y(en(d.serie, t)), r: 4, fill: r > 0 ? "#50fa7b" : "#ff6e6e", stroke: "#21222c", "stroke-width": 2}));
  const raya = s("line", {y1: arr, y2: al - aba, stroke: "#c5c8dc", visibility: "hidden"}), punto = s("circle", {r: 5, fill: COLOR[d.elegida], stroke: "#21222c", "stroke-width": 2, visibility: "hidden"});
  svg.append(raya, punto);
  const mover = e => {
    const r = svg.getBoundingClientRect(), t = Math.min(t1, Math.max(t0, t0 + ((e.clientX - r.left) * an / r.width - izq) / (an - izq - der) * (t1 - t0))), v = en(d.serie, t);
    S.arrastrando = true;
    for (const [k, w] of [["x1", x(t)], ["x2", x(t)], ["visibility", "visible"]]) raya.setAttribute(k, w);
    for (const [k, w] of [["cx", x(t)], ["cy", y(v)], ["visibility", "visible"]]) punto.setAttribute(k, w);
    mirar(t, v, d.otra.length ? en(d.otra, t) : null);
  };
  const dejar = () => { if (!S.arrastrando) return; S.arrastrando = false; raya.setAttribute("visibility", "hidden"); punto.setAttribute("visibility", "hidden"); soltar(); };
  caja.addEventListener("pointerdown", mover); caja.addEventListener("pointermove", mover);
  for (const k of ["pointerleave", "pointercancel", "pointerup"]) caja.addEventListener(k, dejar);
  caja.append(svg);
  return caja;
}
const texto = (x, y, t, ancla) => s("text", {x, y, "text-anchor": ancla}, t);
function en(c, t) {
  if (!c.length) return 0;
  let a = 0, b = c.length - 1;
  while (a < b) { const m = (a + b + 1) >> 1; c[m][0] <= t ? a = m : b = m - 1; }
  const p = c[a], q = c[a + 1];
  return !q || q[0] - p[0] > 900 || t < p[0] ? p[1] : p[1] + (q[1] - p[1]) * (t - p[0]) / (q[0] - p[0]);
}

// ---------------------------------------------------------------- operaciones
PINTAR.operaciones = d => {
  if (!d.hay) return S.cuerpo.replaceChildren(h("div", {clase: "estrecha"}, cabecera(d), modos(d.saldos, refrescar), h("p", {clase: "vacio"}, "Aún no hay datos.")));
  const abiertas = S.ops === "abiertas", lista = abiertas ? d.abiertas : d.ventas;
  S.cuerpo.replaceChildren(h("div", {clase: "estrecha"}, cabecera(d), modos(d.saldos, refrescar),
    fichas([["Vendidas " + d.total_ventas, "ventas"], ["Abiertas " + d.abiertas.length, "abiertas"]], S.ops, v => { S.ops = v; S.abierto.clear(); PINTAR.operaciones(d); }),
    fichas([["Todas", "cartera"], ...d.estrategias.map(x => [x.titulo, x.nombre])], d.elegida, elegir),
    !abiertas && d.total_ventas > 0 && h("p", {clase: "nota bloque"}, d.ganadas + " de " + d.total_ventas + " ganadas, " + dolares(d.sacado, true) + " en total."),
    lista.length ? listaOperaciones(lista, abiertas, d) : h("p", {clase: "vacio"}, abiertas ? "Ninguna posición abierta." : "Aún no ha vendido nada."),
    !abiertas && d.total_ventas > d.ventas.length && h("p", {clase: "nota"}, "Se ven las " + d.ventas.length + " últimas.")));
};
function listaOperaciones(lista, abiertas, d) {
  return h("ul", {clase: "lista"}, lista.map(o => {
    const clave = o.mint + (o.hora || o.entrada), abierta = S.abierto.has(clave), li = h("li", {});
    const pintar = si => li.replaceChildren(h("button", {clase: "fila", "aria-expanded": String(si), onclick: () => { si ? S.abierto.delete(clave) : S.abierto.add(clave); pintar(!si); }},
      h("span", {clase: "nombre"}, h("i", {fondo: COLOR[o.estrategia]}), o.moneda), h("span", {clase: "valor " + tono(o.resultado)}, dolares(o.resultado, true)),
      h("span", {clase: "nota"}, abiertas ? TITULO[o.estrategia] + ", hace " + duracion(d.ahora - o.hora) : o.motivo.charAt(0).toUpperCase() + o.motivo.slice(1) + ", " + cuando(o.salida)), h("span", {clase: "nota"}, pct(o.pct))),
      ...si ? [h("div", {clase: "detalle"},
        h("span", {}, abiertas ? "Puestos " + dolares(o.puesto) + ", valen " + dolares(o.vale) + ". Precio " + pct(o.precio_pct) + "." : TITULO[o.estrategia] + ". Puestos " + dolares(o.puesto) + ", duró " + duracion(o.salida - o.entrada) + "."),
        o.plan && h("span", {}, (o.aguanta ? "Ha caído hasta el stop y aguanta. Vende si rebota a " : "La IA vende a ") + pct(o.plan[0]) + " o si baja a " + pct(o.plan[1]) + "."), o.porque && h("span", {}, o.porque), h("span", {clase: "nota"}, o.traza), h("code", {}, o.mint),
        h("a", {href: "https://dexscreener.com/solana/" + encodeURIComponent(o.mint), target: "_blank", rel: "noopener noreferrer"}, "Verla en DexScreener"))] : []);
    pintar(abierta);
    return li;
  }));
}

// ---------------------------------------------------------------- actividad
PINTAR.actividad = d => {
  let lista = S.cuerpo.querySelector(".lineas");
  if (!lista) {
    lista = h("div", {clase: "lineas"});
    let espera;
    const buscar = h("input", {clase: "campo", type: "search", placeholder: "Buscar", "aria-label": "Buscar moneda o texto", value: S.busca, maxlength: 60,
      oninput: () => { clearTimeout(espera); espera = setTimeout(() => { S.busca = buscar.value.trim(); S.pintado = ""; refrescar(); }, 300); }});
    const quien = h("select", {clase: "campo", "aria-label": "Agente", onchange: () => { S.agente = quien.value; S.pintado = ""; refrescar(); }},
      h("option", {value: ""}, "Todos"), Object.keys(AGENTE).map(a => h("option", {value: a, selected: a === S.agente}, nombreAgente(a))));
    const cambiar = () => { S.cuerpo.replaceChildren(); S.pintado = ""; refrescar(); };
    S.cuerpo.replaceChildren(h("div", {clase: "estrecha"}, modos(null, cambiar), fichas([["Todo", "todo"], ["Compras y ventas", "operaciones"], ["Rechazadas", "rechazadas"]], S.reg, v => { S.reg = v; cambiar(); }),
      h("div", {clase: "filtros"}, buscar, quien), h("div", {clase: "bloque"}, lista)));
  }
  lista.replaceChildren(...d.lineas.length ? d.lineas.map(([t, agente, marca, que]) => h("div", {clase: "linea"},
    h("div", {clase: "quien"}, h("span", {}, cuando(t)), h("b", {color: AGENTE[agente] || COLOR.otra}, nombreAgente(agente)), TITULO[marca] && marca !== "cartera" && h("span", {color: COLOR[marca]}, TITULO[marca])),
    h("div", {clase: tonoLinea(que, marca)}, que.replace(/ {2,}/g, " ").replace(/\((\w{4})\w{24,}(\w{4})\)$/, "($1…$2)")))) : [h("p", {clase: "vacio"}, "Nada con estos filtros.")]);
};
const nombreAgente = a => a === "IA" ? a : a.charAt(0) + a.slice(1).toLowerCase();
const tonoLinea = (x, marca) => /fallo|ha fallado|PARA:|llega al tope/.test(x) ? "aviso" : marca === "rechazadas" ? (x.includes(": comprándola, +") ? "sube" : "")
  : x.startsWith("VENDE ") ? (/\+\d+\.\d\d \$/.test(x) ? "sube" : "baja") : "";

// ---------------------------------------------------------------- cambios
PINTAR.cambios = d => {
  if (d.falta) return S.cuerpo.replaceChildren(h("div", {clase: "estrecha"}, h("h2", {}, "Cambios del código"), h("p", {clase: "vacio"}, d.falta === "git"
    ? "Falta git en el ordenador del bot. En Windows: winget install Git.Git, y vuelve a encender la web." : "Aún no hay historial. Vuelve a encender la web para traerlo.")));
  const filas = [h("h2", {}, "Cambios del código")];
  if (d.sin_guardar) filas.push(h("ul", {clase: "lista"}, cambio({id: "ahora", titulo: "Cambios sin guardar en git", nota: plural(d.sin_guardar, "archivo", "archivos")})));
  let dia = "", ul = null;
  for (const c of d.cambios) {
    const suyo = new Date(c.hora * 1000).toLocaleDateString("es-ES", {weekday: "long", day: "numeric", month: "long"});
    if (suyo !== dia) { dia = suyo; ul = h("ul", {clase: "lista"}); filas.push(h("p", {clase: "dia"}, suyo.charAt(0).toUpperCase() + suyo.slice(1)), ul); }
    ul.append(cambio({...c, nota: hora(c.hora) + ", " + plural(c.archivos, "archivo", "archivos")}));
  }
  S.cuerpo.replaceChildren(h("div", {clase: "estrecha"}, filas));
};
function cambio(c) {
  const li = h("li", {}), detalle = h("div", {clase: "detalle"}); let si = false;
  const boton = h("button", {clase: "fila", "aria-expanded": "false", onclick: async () => {
    si = !si; boton.setAttribute("aria-expanded", String(si));
    if (!si) return detalle.remove();
    detalle.replaceChildren(h("span", {clase: "nota"}, "Leyendo…")); li.append(detalle);
    try {
      const x = await pedir("cambios?cual=" + c.id);
      detalle.replaceChildren(...c.cuerpo ? [h("p", {}, c.cuerpo)] : [], ...x.archivos.map(a => h("div", {clase: "archivo"},
        h("div", {}, h("span", {}, a.archivo + (a.nuevo ? " (nuevo)" : a.borrado ? " (borrado)" : "")), h("span", {clase: "sube"}, "+" + a.mas), h("span", {clase: "baja"}, "\u2212" + a.menos)),
        a.lineas.length > 0 && h("pre", {tabindex: "0"}, a.lineas.map(l => h("span", {clase: {"+": "mas", "-": "menos", "@": "salto"}[l[0]]}, l || " ")), a.quedan > 0 && h("span", {clase: "salto"}, "Y " + a.quedan + " líneas más")))));
    } catch (e) { detalle.replaceChildren(h("span", {clase: "aviso"}, e.message)); }
  }}, h("span", {clase: "nombre"}, c.titulo), c.mas !== undefined ? h("span", {clase: "nota"}, h("span", {clase: "sube"}, "+" + c.mas), " ", h("span", {clase: "baja"}, "\u2212" + c.menos)) : h("span", {}), h("span", {clase: "nota"}, c.nota), h("span", {}));
  li.append(boton);
  return li;
}

// ---------------------------------------------------------------- cuenta
PINTAR.cuenta = d => {
  const c = d.ultimo_correo, b = d.bot;
  S.cuerpo.replaceChildren(h("div", {clase: "estrecha"}, cabecera(b),
    h("section", {}, h("h2", {}, "Bot"), h("p", {clase: "nota"}, b.marcha ? "Corre en su ordenador, aunque cierres esto." : "Está parado: no mira ni compra."),
      h("button", {clase: "boton separado", onclick: () => moverBot(b)}, b.marcha ? "Parar el bot" : "Arrancar el bot")),
    h("section", {clase: "bloque"}, h("h2", {}, "Avisos por correo"), h("p", {clase: "nota"}, "Cada entrada manda un aviso a " + d.correo + "."),
      c && h("p", {clase: c.enviado ? "nota" : "aviso"}, c.enviado ? "El último salió " + cuando(c.enviado) + "." : c.fallo ? "El último no ha salido: " + c.fallo + ". Lo sigo intentando." : "Mandando el último…")),
    h("section", {clase: "bloque"}, h("h2", {}, "Sesiones abiertas"), h("ul", {clase: "lista"}, d.sesiones.map(x => h("li", {}, h("div", {clase: "fila"},
      h("span", {clase: "nombre"}, x.equipo), h("span", {clase: "nota"}, x.esta ? "esta" : "vista " + cuando(x.vista)), h("span", {clase: "nota"}, "Desde " + cuando(x.creada) + ", IP " + x.ip), h("span", {}))))),
      h("button", {clase: "boton", onclick: async () => { await pedir("salir", {}).catch(() => {}); pantallaEntrada(); }}, "Salir"),
      h("button", {clase: "boton", onclick: () => preguntar({titulo: "¿Cerrar todas las sesiones?", texto: "También esta. Para volver hace falta otro código.", accion: "Cerrar todas", peligro: true, hacer: () => pedir("echar", {})})}, "Cerrar todas las sesiones")),
    h("section", {clase: "bloque"}, h("h2", {}, "Quién ha entrado y qué ha tocado"), h("ul", {clase: "lista"}, d.accesos.map(x => h("li", {}, h("div", {clase: "fila"},
      h("span", {clase: "nombre"}, x.que), h("span", {clase: "nota"}, cuando(x.hora)), h("span", {clase: "nota"}, x.equipo), h("span", {clase: "nota"}, x.ip))))))));
};

// ---------------------------------------------------------------- arranque
let ancho = innerWidth;
addEventListener("resize", () => { if (innerWidth !== ancho) { ancho = innerWidth; if (S.vista === "cartera" && S.datos) PINTAR.cartera(S.datos); } });
const permiso = location.hash.match(/^#bloquear=([\w.]+)$/);
if (permiso) pantallaBloqueo(permiso[1]);
else pedir("acceso").then(montar).catch(e => { if (e.estado !== 401) pantallaEntrada("No hay conexión con el servidor."); });
