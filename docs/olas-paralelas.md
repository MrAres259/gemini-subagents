# Olas paralelas con contratos (forma de trabajo validada)

> Estado: **documentada, pendiente de implementar en el kit** (ver §6). Validada en el proyecto
> AgentForge (dic 2026): 3 olas de 4 coders en paralelo + 1 integración, más una ola corta de
> correcciones, auditadas por un arquitecto. Fue más rápida que el plan secuencial de §0.1 del README
> y sin el costo 4× de los agentes personalizados, porque cada terminal usa el **agente por defecto**.

## 1. Por qué funciona (y no cuesta 4×)

- El 4× de cuota aplica **solo** a conversaciones con **agente personalizado** (`--agent`,
  `/agent run`, `.agents/agents/*`). Una terminal normal de `agy` con la skill `wave-coder` cobra la
  tasa normal, aunque haya varias abiertas al mismo tiempo.
- El gasto extra de ir en paralelo (cada coder relee el contexto) se controla con **archivos chicos**:
  un `00-CONTEXT.md` estable, un `00-CONTRATOS.md` por ola y una tarea por terminal que solo dice lo
  suyo. Cada conversación arranca corta y no arrastra el historial de las otras tareas.
- Las tareas no chocan porque cada una tiene **Propiedad disjunta** (archivos exclusivos) y programa
  contra **contratos** escritos antes, no contra el código de las demás.
- La integración corre **sola al final** y es la única que puede tocar archivos de todas.

## 2. Roles

| Rol | Quién | Hace | No hace |
|---|---|---|---|
| Arquitecto | Claude (u otra IA/persona) | Diseña la ola, escribe contratos y tareas, da los prompts exactos, audita, escribe correcciones, actualiza la fuente de verdad del proyecto, commit + push | No escribe código de producto salvo que el usuario lo pida |
| Coder | Gemini en `agy` (agente por defecto + skill `wave-coder`) | Ejecuta **una** tarea, toca solo su Propiedad, corre sus pruebas | git, reportes, `npm install` (si no es dueño de `package.json`), levantar servidores (si su tarea no lo dice) |
| Integrador | Un coder más, **solo**, al final | Junta todo: suite completa, typecheck, build, pruebas de punta a punta | Cambiar contratos (si hace falta, se detiene y dice por qué) |
| Usuario | Persona | Abre las terminales, pega los prompts, avisa al arquitecto | — |

## 3. Archivos de una ola (`temp/<proyecto>/`, fuera de git)

```
temp/<proyecto>/
  00-CONTEXT.md            estable: stack, layout, env, contratos permanentes, presupuesto de tokens
  ola-N/
    00-CONTRATOS.md        contratos C1..Cn de ESTA ola + tabla de Propiedad (disjunta)
    W<N>-A-<tema>.md       una tarea por terminal (Propiedad, Pasos, Pruebas)
    W<N>-B-<tema>.md
    W<N>-C-<tema>.md
    W<N>-D-<tema>.md
    W<N>-Z-integracion.md  corre SOLA después de A..D
    PLAN-Nb.md             (si hace falta) correcciones de la auditoría, secuencial, una terminal
```

Plantillas: `templates/wave/`.

**Cómo partir una ola** (lo que funcionó):
- Por **capas con archivos propios**: servidor | lógica núcleo | UI | red/agentes/config. No por
  "features" que cruzan las mismas carpetas.
- Todo lo que dos tareas comparten va en `00-CONTRATOS.md` con **firmas exactas**: rutas HTTP y
  forma de las respuestas, funciones exportadas con parámetros y retorno, mensajes `postMessage`,
  variables de entorno con defaults, nombres de archivos generados.
- Si una tarea depende de un módulo que otra escribe en paralelo: que lo cargue con `import()`
  dinámico o inyección, y que sus pruebas usen un *fake* del contrato.
- Olas **grandes**: 4 tareas de 4-5 pasos cada una rinden más que muchas olas chicas (cada ola cuesta
  un ciclo de auditoría).
- La integración (Z) incluye siempre: `install` si cambió `package.json`, suite completa, typecheck,
  build, arrancar/parar con los scripts del repo, el check externo que importe (conformance, e2e
  con modelo real, etc.) y la limpieza de lo que haya creado.

## 4. El ciclo

1. **Arquitecto** escribe `00-CONTRATOS.md` + tareas y le da al usuario un prompt por terminal:
   ```
   Usa la skill wave-coder. Si en tu workspace no existe temp/<p>/00-CONTEXT.md, detente y responde
   'workspace incorrecto'. Lee temp/<p>/00-CONTEXT.md y temp/<p>/ola-N/00-CONTRATOS.md, y ejecuta
   temp/<p>/ola-N/W<N>-A-<tema>.md paso por paso.
   ```
2. **Usuario** abre una ventana de Windows Terminal con 4 paneles en el repo (§5) y pega un prompt en
   cada uno. Cuando terminan los 4, pega el de `W<N>-Z` en uno solo.
3. **Arquitecto** audita (no basta con que pasen las pruebas):
   - `git status` / diff por archivo contra la Propiedad de cada tarea;
   - suite, typecheck, build; el check externo del proyecto;
   - **ver la app de verdad** (captura con Chrome headless por CDP; en Windows Server usar
     `--incognito`) y probar el flujo principal de punta a punta. En AgentForge, dos bugs que las
     pruebas no veían (preview en blanco y chat aplastado) salieron solo en la captura;
   - revisión de seguridad de lo sensible (orígenes, tokens, CORS, SSRF, escapes).
4. Si algo falla: `PLAN-Nb.md` secuencial y corto, en **una** terminal. Si es chico y no bloquea, se
   pasa como "Paso 0" de la siguiente ola (ahorra un ciclo).
5. Al cerrar: actualizar la fuente de verdad del proyecto (p. ej. `explanation.md`: propósito y mapa
   preciso feature → módulo → código), commit, push a la rama que diga el usuario.

## 5. Abrir 4 paneles en el repo

```bash
D='C:\ruta\al\repo'
wt.exe -w new --title "W-A" -d "$D" \; split-pane -V --title "W-B" -d "$D" \; \
  move-focus left \; split-pane -H --title "W-C" -d "$D" \; \
  move-focus right \; split-pane -H --title "W-D" -d "$D"
```

## 6. Pendiente de implementar en el kit (siguiente sesión)

1. **`launch-wave.ps1`**:
   - `-Contracts <ruta>`: el prompt pasa a "Lee <contexto> y <contratos>, y ejecuta <tarea> paso por
     paso".
   - `-Layout panes` (nuevo default): una sola ventana de Windows Terminal con un panel por tarea
     (`wt split-pane`, hasta 4; más de 4 → segunda ventana); `-Layout windows` conserva lo actual.
   - Excluir `*-Z-*.md`, `00-*.md` y `PLAN-*.md` al expandir comodines, e imprimir al final el prompt
     de la integración Z para pegarlo cuando terminen.
   - `-Integration`: lanza solo `W<N>-Z-*.md` en un panel.
2. **Skill `wave-coder`**: sección "Parallel task" con las reglas que en AgentForge vivían en el
   `AGENTS.md` del proyecto: correr solo sus pruebas, no `install` salvo dueño de `package.json`, no
   levantar/parar servidores salvo que la tarea lo diga, leer `00-CONTRATOS.md` antes de la tarea, y
   en la tarea Z: no cambiar contratos (detenerse y decir archivo y motivo).
3. **`templates/AGENTS.md`**: agregar esas mismas reglas de paralelo al bloque "Rules".
4. **`templates/wave/`** (ya incluido): plantillas de contratos, tarea e integración.
5. **README**: §0.1 deja de decir que el secuencial es la forma recomendada; queda como opción para
   olas chicas o correcciones, y la recomendada pasa a ser esta (enlace a este documento).
6. **Skill del arquitecto** (opcional, del lado de Claude Code): checklist de diseño de ola y de
   auditoría (§3-§4) como skill o como plantilla de memoria.
