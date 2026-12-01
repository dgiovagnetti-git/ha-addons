// Prepara las tablas para verse como "talones" en el celular (ver style.css).
// A cada celda le pone el título de su columna (data-label) y marca qué celda es el título
// de la fila, cuál es el monto principal y cuál el estado. Una plantilla puede marcarlas
// a mano con las clases t-titulo / t-monto; si no, se eligen solas.
(function () {
  function esCabecera(tr) {
    return tr.cells.length > 0 && Array.prototype.every.call(tr.cells, function (c) { return c.tagName === "TH"; });
  }

  function preparar(tabla) {
    var filas = Array.prototype.slice.call(tabla.rows);
    var cab = (tabla.tHead && tabla.tHead.rows[0]) || (filas[0] && esCabecera(filas[0]) ? filas[0] : null);
    if (!cab) return;
    tabla.classList.add("apilable");
    cab.classList.add("cabecera");
    var etiquetas = [];
    Array.prototype.forEach.call(cab.cells, function (th) {
      for (var i = 0; i < th.colSpan; i++) etiquetas.push(th.textContent.trim());
    });

    filas.forEach(function (tr) {
      if (tr === cab || (tabla.tHead && tr.parentNode === tabla.tHead)) return;
      var celdas = Array.prototype.slice.call(tr.cells);
      if (celdas.length === 1 && celdas[0].colSpan > 1) { tr.classList.add("fila-vacia"); return; }
      var col = 0;
      celdas.forEach(function (c) {
        if (!c.hasAttribute("data-label")) c.setAttribute("data-label", etiquetas[col] || "");
        col += c.colSpan;
      });
      if (esCabecera(tr)) { tr.classList.add("fila-total"); return; }

      var visibles = celdas.filter(function (c) { return !c.classList.contains("ocultar-movil"); });
      var estado = tr.querySelector(".estado");
      if (estado) {
        ["vencida", "pendiente", "pagada"].forEach(function (e) {
          if (estado.classList.contains(e)) tr.setAttribute("data-estado", e);
        });
        var celdaEstado = estado.closest("td");
        if (celdaEstado && !celdaEstado.classList.contains("t-titulo")) celdaEstado.classList.add("t-estado");
      }
      var titulo = tr.querySelector(".t-titulo");
      if (!titulo) {
        titulo = visibles.filter(function (c) {
          var a = c.querySelector("a");
          return a && !a.closest("form") && !c.classList.contains("t-estado");
        })[0] || visibles.filter(function (c) { return !c.classList.contains("t-estado"); })[0];
        if (titulo) titulo.classList.add("t-titulo");
      }
      if (!tr.querySelector(".t-monto")) {
        var monto = visibles.filter(function (c) {
          return c.classList.contains("num") && c !== titulo && c.textContent.trim() !== "";
        })[0];
        if (monto) monto.classList.add("t-monto");
      }
    });
  }

  // "Volver": si llegaste desde otra pantalla de la app (no un formulario), vuelve a esa misma
  // pantalla con sus filtros y donde estabas; si no, va a la página de arriba (el href).
  function prepararVolver() {
    var v = document.querySelector("a.volver");
    if (!v || !document.referrer) return;
    try {
      var r = new URL(document.referrer);
      if (r.origin !== location.origin || r.pathname === location.pathname) return;
      if (/\/(nueva|editar)\/?$/.test(r.pathname)) return;
      v.addEventListener("click", function (ev) { ev.preventDefault(); history.back(); });
    } catch (e) { /* sin referrer válido: queda el link */ }
  }

  function iniciar() {
    prepararVolver();
    Array.prototype.forEach.call(document.querySelectorAll(".tabla table"), preparar);
    // Cerrar el menú "Más" al tocar fuera de él
    document.addEventListener("click", function (ev) {
      Array.prototype.forEach.call(document.querySelectorAll("details.mas[open]"), function (d) {
        if (!d.contains(ev.target)) d.removeAttribute("open");
      });
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", iniciar);
  else iniciar();
})();
