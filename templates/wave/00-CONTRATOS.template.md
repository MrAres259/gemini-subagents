# Ola N: contratos compartidos por W<N>-A … W<N>-D (léelos antes de tu tarea)

Objetivo de la ola en 3-4 líneas: qué podrá hacer el usuario al terminar.

## C1. <Nombre del contrato> (dueño: W<N>-A)
- Firma exacta: ruta HTTP + cuerpo + respuesta, o `export function f(a, b) → {ok:true, ...} | {ok:false, reason}`.
- Defaults y variables de entorno nuevas (nombre, default, uso).
- Errores: qué se rechaza y con qué forma.

## C2. <Nombre> (dueño: W<N>-B)
...

## Cn. Propiedad (disjunta)
| Tarea | Es dueña de |
|---|---|
| W<N>-A | `server/**`, `server/test/**`, `.env.example` |
| W<N>-B | ... |
| W<N>-C | ... |
| W<N>-D | ... |
| W<N>-Z | solo correcciones en archivos de A-D; si un arreglo cambia un contrato, se detiene y lo dice |
