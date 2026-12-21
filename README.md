# gemini-subagents · agent-guard

Kit para que los agentes y subagentes de **Antigravity (Gemini)** trabajen rápido y **nunca se
queden colgados** en la terminal, en cualquier proyecto de la máquina, sin depender de que el
modelo "recuerde" reglas.

Incluye:

- **`agent-guard`**: un *hook* global que revisa cada comando de terminal **antes** de que se ejecute
  y lo corrige (timeouts, bloqueos, modo de un solo proceso, fuera del sandbox).
- **`run-safe.ps1`**: el envoltorio que ejecuta los comandos sin que puedan colgarse.
- La skill **`wave-coder`**: convierte al **agente por defecto** (cuota normal) en un coder
  disciplinado que ejecuta un plan escrito por el arquitecto. **Forma recomendada: un solo agente en
  una sola ventana con un plan secuencial** (§0.1).
- **`launch-wave.ps1`**: alternativa para lanzar varias tareas en paralelo, una ventana por tarea,
  revisando `/usage` antes de lanzar.
- 7 agentes `coder-alpha` … `coder-eta` (**obsoletos**: desde la CLI 1.5.17 cuestan ~4× de cuota;
  ver §0; solo se instalan con `-WithCustomAgents`).
- **Reglas siempre activas** para los agentes (`terminal-execution.md` y `token-budget.md`),
  plantillas por proyecto y un instalador.

---

## 0. Cuota: no uses agentes personalizados para las olas (desde la CLI 1.5.17)

**Qué pasó.** Desde **Antigravity CLI 1.5.17** (25 nov 2026), una conversación que corre un
**agente personalizado** (`--agent`, `/agent run`, `.agents/agents/*`, `~/.gemini/config/agents/*`,
agentes de plugins y sus subagentes) consume cuota a una tasa mayor que el agente por defecto. Un
mantenedor lo confirmó como **intencional** en
[google-antigravity/antigravity-cli#1890](https://github.com/google-antigravity/antigravity-cli/issues/1890),
con una medición de **4×**. El changelog no lo menciona.

**Medido en esta máquina** (transcripciones de `~/.gemini/antigravity-cli/conversations`, mismo
modelo `Gemini 4 Hydrogen (High)` y mismo tipo de ola de 5 coders):

| Ventana de 5 h hasta agotarse | CLI | Llamadas | Tokens |
|---|---|---|---|
| 20 nov (Hydrogen XHigh) | 1.5.13 | 499 | 6.2 M |
| 26 nov, tarde | 1.5.16 | 447 | 5.6 M |
| 26–27 nov, noche (la CLI se actualizó a las 00:12) | 1.5.18 | 168 | 1.8 M |
| 27 nov | 1.5.18 | 88–190 | 1.4–2.5 M |
| 28 nov | 1.5.20 | 133–168 | 1.3–1.8 M |

El costo por llamada no cambió (~125 k tokens de contexto en promedio, antes y después); lo que
cambió es cuánto cobra cada una. Además, las olas del 26 y 27 a tasa 4× dejaron la **cuota semanal**
de Gemini en 9 %, y por eso cada ventana de 5 h termina antes.

**Qué hacer.**

- Las olas se trabajan con **un solo agente y un plan secuencial** (§0.1). Si de verdad necesitas
  paralelo, **`launch-wave.ps1`** abre una sesión interactiva de `agy` por tarea,
  **sin `--agent`**, con el prompt `Usa la skill wave-coder. … Lee <contexto> y ejecuta <tarea>`.
  Las instrucciones del coder viven en la skill `wave-coder` (lo que recomienda el mantenedor: reglas
  o skills en lugar de agentes). El hook y las reglas aplican igual que en cualquier sesión, y los
  permisos funcionan como en tus sesiones normales.
- El script lee `agy -p /usage` y **no lanza** si el pool del modelo está por debajo de
  `-MinRemaining` (15 % por defecto, en 5 h o semanal), salvo que pases `-Force`. Los modelos Claude y
  GPT (`-Model claude-sonnet-4-6`) usan **otro pool**, con su propia cuota.
- Revisa tu cuota cuando quieras con `agy -p "/usage"` (en Git Bash: `MSYS_NO_PATHCONV=1 agy -p "/usage"`,
  porque si no convierte `/usage` en una ruta).
- No pidas al agente que lance subagentes, swarms ni workflows para repartir la ola: no sabemos cómo
  se cobran, y `define_subagent` crea subagentes sin hook ni reglas.

```powershell
# Ola de 3 tareas en el pool de Gemini, desde la raíz del repo
& "$env:USERPROFILE\agent-tools\launch-wave.ps1" -Workspace . `
    -Context temp\proyecto\00-CONTEXT.md `
    -Task temp\proyecto\ola-1\W1-A-api.md, temp\proyecto\ola-1\W1-B-ui.md, temp\proyecto\ola-1\W1-C-tests.md

# Lo mismo en el pool de Claude, o con un comodín; -DryRun muestra los prompts sin abrir nada
& "$env:USERPROFILE\agent-tools\launch-wave.ps1" -Workspace . -Context temp\proyecto\00-CONTEXT.md `
    -Task temp\proyecto\ola-1\*.md -Model claude-sonnet-4-6 -DryRun
```

En modo headless (`agy -p`) en Windows Server no existe `--mode auto` (requiere el sandbox de
Windows 11 24H2), y un permiso que haría falta pedir se **deniega solo**. Por eso el script abre
ventanas interactivas y no usa `-p` para las tareas.

> **Nuevo (dic 2026):** la forma validada más rápida son las **olas paralelas con contratos**: 4
> terminales con el agente por defecto (sin `/agent`, sin el 4×), una tarea con Propiedad disjunta
> cada una, y una integración al final. Ver [`docs/olas-paralelas.md`](docs/olas-paralelas.md)
> (documentada; los cambios al kit para soportarla están listados ahí, §6). El plan secuencial de
> abajo queda para olas chicas y correcciones.

### 0.1 Forma recomendada: un agente, una ventana, un plan secuencial

Varias ventanas en paralelo multiplican el gasto: cada agente relee el contexto compartido y cada
llamada reenvía su propio historial. Desde el 29 nov 2026 las olas se trabajan así, y es la forma que
mejor ha funcionado:

1. **El arquitecto** (otra IA o una persona) escribe en el repo, en `temp/<proyecto>/`:
   - `00-CONTEXT.md`: contratos compartidos, reglas de presupuesto de tokens y el comando de pruebas.
   - `ola-N/PLAN.md`: pasos numerados (`Paso 0`, `Paso 1`…). Cada paso trae su **Propiedad** (los
     únicos archivos que puede tocar), qué hacer con rutas y líneas concretas, y **sus pruebas**.
     Van primero los pasos pequeños, porque cada llamada arrastra el historial de los anteriores.
2. **Una sola ventana** de `agy` abierta en el repo, con el modelo que quieras (por ejemplo
   `Gemini 4 Hydrogen (High)`) y **sin `/agent`**. Se pega un solo prompt:

   ```
   Usa la skill wave-coder. Si en tu workspace no existe temp/<proyecto>/00-CONTEXT.md, detente y
   responde 'workspace incorrecto'. Lee temp/<proyecto>/00-CONTEXT.md y ejecuta
   temp/<proyecto>/ola-N/PLAN.md paso por paso.
   ```

3. El agente hace los pasos en orden, corre las pruebas de cada uno y **se detiene** en el primero que
   no pase. Su mensaje final es de pocas líneas; no escribe reportes ni usa git.
4. El arquitecto audita el diff y corre la suite. Si algo falla, escribe un plan corto de correcciones
   (`ola-Nb`) que se ejecuta en la misma ventana: *"Lee temp/<proyecto>/ola-N/PLAN-Nb.md y ejecútalo."*
5. Al cerrar, el arquitecto hace el commit y el push.

Una ola grande se puede partir en varias conversaciones (*"ejecuta solo los Pasos 0 a 2"*), porque el
contexto crece con cada paso.

**Medido:** con el agente por defecto, 29 llamadas y ~191 k tokens gastaron el 3 % de la ventana de
5 h (≈ 6.4 M tokens por ventana, la tasa de antes de la 1.5.17). Con agentes personalizados la misma
ventana rendía 1.3–2.5 M.

---

## 1. El problema (medido, no supuesto)

Diagnóstico hecho el 2026-10-04 en Windows Server con Antigravity CLI, sobre transcripciones reales
de olas de subagentes y pruebas reproducibles:

| Hallazgo | Evidencia |
|---|---|
| **El sandbox de terminal hace casi todo lento** | De 540 comandos ejecutados dentro del sandbox, **539** superaron la ventana síncrona de 10 s (un `Test-Path` tardó **614 s**). Fuera del sandbox: mediana **3–5 s**. |
| **Dentro del sandbox los procesos se congelan** | Un PowerShell que lanzó `node` se congeló (0 % CPU); `node --test` giró al 100 % de CPU durante minutos; `Process.WaitForExit(1000)` nunca regresó. La misma batería (vitest ×3 pools, `node --test`, `spawnSync`, pytest, `next build`, `tsc`) termina en **17 s** fuera del sandbox. |
| **`WaitMsBeforeAsync` está topado en 10 000 ms** | Cualquier comando de más de 10 s se va a segundo plano, pida lo que pida el agente, y el agente gasta turnos esperándolo. |
| **Salir del sandbox pide aprobación** | En el modo `proceed-in-sandbox` cada comando fuera del sandbox pide permiso; un subagente oculto no puede contestar y espera para siempre. |
| **Los subagentes creados al vuelo no heredan nada** | `define_subagent` siempre escribe `inheritCustomizations: false` (no tiene parámetro para cambiarlo): esos subagentes no cargan reglas, ni `AGENTS.md`, **ni hooks**. |

Conclusión: no era vitest, ni Next, ni `spawnSync` en particular. Era el entorno. Las reglas en
prompts no bastan, porque los subagentes ni siquiera las reciben. La solución tiene que ser mecánica.

---

## 2. Cómo funciona

Cada `run_command` de cualquier agente pasa por `guard.py` (hook `PreToolUse` registrado en
`~/.gemini/config/hooks.json`):

```
 agente pide: npm test
        │
        ▼
 ┌───────────── agent-guard ─────────────┐
 │ ¿git push / gh / servidor en primer   │──► DENEGADO (con instrucciones de qué hacer)
 │  plano / Set-ExecutionPolicy?         │
 │ ¿lectura rápida? (Get-ChildItem, ...) │──► pasa tal cual
 │ todo lo demás:                        │
 │   + modo un-proceso (vitest threads,  │
 │     node --test-isolation=none, jest  │
 │     --runInBand)                      │
 │   + envuelto en run-safe.ps1 (base64) │
 │   + fuera del sandbox, auto-aprobado  │
 └───────────────────────────────────────┘
        │
        ▼
 run-safe.ps1: stdin vacío · entorno CI/sin telemetría/UTF-8 · timeout total + timeout
 de inactividad · mata el árbol de procesos (exit 124) · termina con UNA línea:
 [run-safe] exit=0 completed elapsed=1.6s cmd=npm test -- --pool=threads
```

Resultado verificado en una sesión real de Antigravity (sandbox activo, sin auto-aprobaciones),
**también desde un subagente `coder-alpha`**:

| Comando | Antes | Ahora |
|---|---|---|
| `Get-ChildItem src` | 45–600 s | ~1 s |
| `npm test` (vitest) | cuelgue de 4 h | 1.6 s |
| `git push origin main` | — | bloqueado |

### Presupuesto de tokens (`budget`)

Todo lo que devuelve una herramienta se queda en el contexto del agente y **se reenvía en cada
turno siguiente**, con cargo a una cuota que comparten todos los agentes en paralelo. El 2026-11-28,
cinco agentes agotaron una cuota de 5 horas en 4 minutos, sobre todo por una línea de HTML de 145 KB
impresa con `Select-String` y por archivos de 100 KB leídos y reescritos completos. Por eso el hook
también se registra para `view_file` y `write_to_file`:

| Llamada | Regla (valores por defecto) |
|---|---|
| Cualquier comando envuelto | `run-safe.ps1 -Tail 150 -MaxLineChars 300`: últimas 150 líneas por flujo, y cada línea más larga se corta con `...[+N chars]` |
| `Get-Content`/`cat`/`type`/`more`, `Select-String`/`rg`/`grep`/`findstr` y `-Recurse` | Ya no pasan tal cual: se envuelven para que su salida quede recortada |
| Imprimir un binario u ofimático (`.zip`, `.pdf`, `.xlsx`, `.sqlite`…), un archivo marcado `heavy_paths` o uno de más de 40 KB sin límite (`-TotalCount`/`-Tail`/`-First`) | Se deniega, y el mensaje explica qué hacer en su lugar |
| Buscar en un archivo de líneas larguísimas (minificado o HTML de una sola línea) | Se deniega |
| `view_file` de más de 40 KB | Exige `StartLine`/`EndLine` con un rango de 400 líneas como máximo; las imágenes no cuentan |
| `write_to_file` sobre un archivo existente de más de 30 KB | Se deniega: se edita en su lugar con `replace_file_content` |

Se ajusta en `.agent-guard.json` con el bloque `budget` (ver §5). Cada decisión queda en
`logs/guard.log` (`"action": "deny_budget"`). La regla `token-budget.md` (siempre activa) y la
plantilla de los coders explican lo mismo al agente. Además, los coders conservan `search_web`
(resultados cortos) pero ya no tienen `read_url_content`: el hook no puede recortar lo que esa
herramienta devuelve, y una página de documentación entra completa (100–200 KB) al contexto. Para
leer una página, el coder la descarga a disco con un script y resume solo lo que necesita.

**Limitación observada:** en `guard.log` solo aparecen llamadas de `run_command`; Antigravity no
parece pasar `view_file` ni `write_to_file` por el hook. Los límites de lectura y reescritura de
archivos dependen, en la práctica, de la regla `token-budget.md` y de la skill `wave-coder`; los
límites de salida de la terminal sí se aplican.

Si el guard falla internamente, deja pasar el comando sin cambios (y lo registra). Pero ojo: si el
**proceso** del hook no arranca (por ejemplo, Python no está en el PATH), Antigravity **bloquea todos
los comandos**. Por eso el instalador hace una auto-verificación.

**Guard global y guard del proyecto a la vez.** Si un repo trae su propia copia del hook
(`.agents/hooks.json` → `.agents/agent-guard/guard.py`) además del global, Antigravity ejecuta las
dos. La primera envuelve el comando (`run-safe.ps1 … -B64 …`) y la segunda recibe ese comando ya
envuelto. Antes respondía `{}` (sin decisión) y Antigravity lo trataba como **denegación sin
mensaje**: todo comando envuelto fallaba con *"tool call denied by pre-tool hook"*. Ahora la segunda
decodifica el contenido, lo vuelve a revisar contra `deny_patterns` y el presupuesto, y lo aprueba
explícitamente (`"action": "skip_wrapped"` en el log). Así, envolver un `git push` en base64 no se
salta la política.

---

## 3. Instalación (primera vez o máquina nueva)

### Requisitos
- Windows con PowerShell 5.1+ (viene con Windows).
- **Antigravity CLI** (`agy`) instalado y con sesión iniciada.
- **Python 3.9+** en el PATH (el guard es Python, sin dependencias externas).
- `pytest` solo si quieres correr las pruebas del propio kit.

### Pasos

```powershell
# 1. Traer el kit a %USERPROFILE%\agent-tools
cd $env:USERPROFILE
git clone https://github.com/MrAres259/gemini-subagents.git agent-tools

# 2. Instalar (hook, reglas, skill wave-coder, launch-wave, variables de entorno)
powershell -NoProfile -ExecutionPolicy Bypass -File agent-tools\install.ps1
```

Debe terminar con `self-check: OK` y un resumen que incluye la skill `wave-coder`. Los agentes
`coder-*` solo se instalan con `-WithCustomAgents` (§4).

```powershell
# 3. PASO MANUAL (una vez por máquina): permiso para correr fuera del sandbox
#    En %USERPROFILE%\.gemini\antigravity-cli\settings.json, dentro de
#    "permissions": { "allow": [ ... ] }, añade esta línea:
#        "unsandboxed(regex:.*)"
```

Sin ese permiso, cada comando fuera del sandbox pide aprobación y los subagentes se quedan
esperando. Solo afecta a comandos de terminal; el guard sigue filtrándolos.

**4. Reinicia Antigravity** (todas las sesiones) para que cargue el hook, los agentes y las variables.

### Verificar que funciona (2 minutos)

1. En una sesión nueva, dentro de cualquier repo, pide: *"corre `Get-ChildItem` y `git status`"*.
2. Abre `%USERPROFILE%\agent-tools\logs\guard.log`: debe haber una línea JSON por comando
   (`"action": "pass"`, `"wrap"` o `"deny_..."`).
3. Pide: *"usa la skill wave-coder y dime en una línea qué reglas sigues"*: debe mencionar la
   Propiedad, las pruebas por paso y que no usa git.
4. Opcional, pruebas del kit:
   ```powershell
   cd $env:USERPROFILE\agent-tools
   python -m pytest test_guard.py -q     # lógica del guard (29 pruebas)
   python e2e_guard.py                   # ejecución real: exit codes, comillas, matar cuelgues
   ```

---

## 4. Los subagentes `coder-alpha` … `coder-eta` (obsoletos)

> **Ya no se usan para las olas.** Desde la CLI 1.5.17 cuestan ~4× de cuota (§0). El instalador ya
> no los instala salvo con `-WithCustomAgents`, y quita los que había instalado. Sus instrucciones
> viven ahora en la skill `skills/wave-coder/SKILL.md`, que usa `launch-wave.ps1`. Esta sección queda
> como referencia.

Siete programadores **full-stack** (Python/FastAPI, TypeScript/React/Next.js, datos, scripts,
pruebas) pensados para trabajar **en paralelo** en un mismo repo, cada uno con su archivo de tarea.

- Se instalan en `%USERPROFILE%\.gemini\config\agents\<nombre>\agent.md`, disponibles en todos los
  proyectos.
- Tienen `inheritCustomizations: true`: **heredan el guard, la regla siempre activa y el `AGENTS.md`**
  del repo. Los que crea `define_subagent` no.
- Sus instrucciones: leer `AGENTS.md` → contexto compartido → su tarea; tocar solo los archivos de su
  lista de propiedad; **nunca usar git**; no escribir reportes; probar solo sus propios archivos;
  esperar comandos largos con `schedule` (sin sondear); no levantar servidores en primer plano.

### Cómo usarlos

Dile al orquestador al inicio de la sesión o de cada ola:

> Usa los subagentes existentes coder-alpha … coder-eta (invócalos por nombre). No definas
> subagentes nuevos con define_subagent.

Formato de lanzamiento por tarea:

```
/agent run coder-alpha --name="PRJ-W1A-Core" "Lee AGENTS.md y temp/<proyecto>/00-CONTEXT.md, y ejecuta temp/<proyecto>/ola-1/W1-A-core.md"
/agent run coder-beta  --name="PRJ-W1B-Api"  "Lee AGENTS.md y temp/<proyecto>/00-CONTEXT.md, y ejecuta temp/<proyecto>/ola-1/W1-B-api.md"
```

### Cómo modificarlos

Los siete salen de **una sola plantilla**: `agents/coder.template.md`. Edítala y vuelve a correr
`install.ps1` (regenera y copia los siete). Para cambiar los nombres o la cantidad, edita `NAMES` en
`agents/make_agents.py`.

---

## 5. Configuración por proyecto

Todo es opcional; sin nada, aplican los valores globales.

### `AGENTS.md` (en la raíz del repo)
Comandos y reglas del proyecto para los agentes: cómo correr pruebas, build, cómo levantar/detener
la app, qué está prohibido. Plantilla: `templates/AGENTS.md`. Viaja con el git del repo.

### `.agent-guard.json` (en la raíz del repo o en cualquier carpeta padre)
Ajusta el guard para ese proyecto (gana el más interno; las listas se suman):

```json
{
  "categories": { "test": { "timeout": 120, "idle": 45 }, "build": { "timeout": 600, "idle": 180 } },
  "env": { "NEXT_AGENT_BUILD": "1" },
  "bypass_sandbox": "all",
  "inject_single_process_flags": true,
  "passthrough_patterns": ["^make\\s+lint$"],
  "daemon_patterns": ["\\bmi-servidor-dev\\b"],
  "never_wrap_patterns": ["^docker\\s+compose\\s+logs"],
  "deny_patterns": ["\\bterraform\\s+apply\\b"],
  "budget": {
    "max_output_lines": 150, "max_line_chars": 300,
    "view_max_bytes": 40000, "view_max_lines": 400, "overwrite_max_bytes": 30000,
    "heavy_paths": ["/reference/compatibility/[^/]+\\.json$", "/tests/data/scans/"]
  }
}
```

| Clave | Para qué |
|---|---|
| `categories` | timeout total / de inactividad (s) por tipo: `test`, `build`, `install`, `other` |
| `env` | variables que reciben todos los comandos envueltos |
| `bypass_sandbox` | `never` / `wrapped` / `all` (ver §6) |
| `inject_single_process_flags` | activar o no `--pool=threads`, `--test-isolation=none`, `--runInBand` |
| `passthrough_patterns` | comandos que no se envuelven (rápidos y seguros) |
| `daemon_patterns` | más procesos que se consideran servidores y se bloquean en primer plano |
| `never_wrap_patterns` | comandos que se ejecutan tal cual |
| `deny_patterns` | más comandos prohibidos (regex) |
| `budget` | límites de salida y lectura (§2, "Presupuesto de tokens"); `heavy_paths` son regex sobre la ruta absoluta con `/`, siempre denegadas; `"enabled": false` lo apaga |

Los valores globales de la máquina están en `agent-tools\guard.config.json` (lo crea el instalador).

---

## 6. Sandbox y seguridad

`bypass_sandbox` decide si los comandos corren fuera del sandbox de terminal de Antigravity:

| Modo | Efecto |
|---|---|
| `all` (instalado por defecto) | todo comando permitido corre fuera del sandbox, auto-aprobado por el guard. Lo único que resuelve tanto los cuelgues como la lentitud de los comandos rápidos. |
| `wrapped` | solo lo que el guard envuelve (tests, builds, scripts) sale; lo rápido sigue pagando ~45–60 s dentro. |
| `never` | no toca el sandbox; los cuelgues dentro del sandbox siguen ocurriendo. |

**Qué pierdes fuera del sandbox:** el proxy de red y que `.git` sea de solo lectura. **Qué lo
sustituye:** el guard bloquea siempre las escrituras de git y GitHub (`commit`, `push`, `reset`,
`checkout`, `gh`…), `Set-ExecutionPolicy`, `format` y los servidores en primer plano; y puedes añadir
más prohibiciones con `deny_patterns`.

Cambiar de modo: `install.ps1 -SandboxMode wrapped` (o `never` / `all`).

---

## 7. Migrar a otra máquina

1. En la máquina actual, asegúrate de haber hecho `git push` de cualquier cambio a este repo
   (por ejemplo, si editaste la plantilla de los agentes).
2. En la máquina nueva sigue la **§3 completa**: requisitos → `git clone` → `install.ps1` →
   **paso manual del permiso** → reiniciar Antigravity → verificar.
3. Los proyectos traen sus propios `AGENTS.md` y `.agent-guard.json` en su git; no hay nada más que
   copiar.

**Qué NO se copia a mano:** `~/.gemini/config/hooks.json`, `~/.gemini/config/rules/`,
`~/.gemini/config/agents/`, `guard.config.json` y las variables de entorno. El instalador los genera.

---

## 8. Solución de problemas

| Síntoma | Causa probable | Qué hacer |
|---|---|---|
| **Todos** los comandos fallan con "pre-tool hook failure" | el hook no puede ejecutarse | `python --version` en una terminal nueva; vuelve a correr `install.ps1` y revisa `self-check` |
| Los comandos envueltos fallan con "tool call denied by pre-tool hook" **sin mensaje**, y en `guard.log` aparecen como `wrap` | guard global y del proyecto sin la corrección de §2 | actualiza (`git pull`) y copia `guard.py` también a `.agents/agent-guard/` del repo; no hace falta reiniciar Antigravity |
| El agente dice que no puede seguir porque las pruebas de un paso no pasan | la skill se detiene a propósito en el primer paso en rojo | el arquitecto revisa, corrige el plan y le pide continuar desde ese paso |
| "hook configuration error: Errno 22" | la ruta del script del hook tiene comillas | reinstala (el instalador usa la ruta sin comillas o en formato 8.3) |
| El agente dice que un comando necesita permiso "unsandboxed" | falta el paso manual de la §3 | añade `"unsandboxed(regex:.*)"` y reinicia |
| Un subagente no aparece en `guard.log` | fue creado con `define_subagent` | no lances subagentes: usa un solo agente con la skill `wave-coder` (§0.1) |
| `exit=124 KILLED` | el comando se colgó o dejó de escribir salida | leer el log que indica la línea `[run-safe]`; ajustar `categories` si de verdad es lento |
| Un comando legítimo aparece bloqueado | coincide con `deny_patterns` o con un patrón de servidor | lánzalo desacoplado o ajusta `.agent-guard.json` del proyecto |

Para registrar también el payload crudo de cada llamada: arranca Antigravity con
`AGENT_GUARD_DEBUG=1` en el entorno.

---

## 9. Actualizar o desinstalar

```powershell
cd $env:USERPROFILE\agent-tools
git pull
powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1            # actualizar
powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1 -Uninstall # quitar hook, regla, agentes y permiso
```

`-Uninstall` conserva esta carpeta y sus logs.

---

## 10. Archivos

| Archivo | Qué es |
|---|---|
| `guard.py` | el hook (`PreToolUse` sobre `run_command`, `view_file` y `write_to_file`) |
| `launch-wave.ps1` | lanza una ola: una ventana de `agy` por tarea, agente por defecto, con revisión de `/usage` (§0) |
| `skills/wave-coder/SKILL.md` | instrucciones del coder para las olas (se instala en `~/.gemini/config/skills/`) |
| `run-safe.ps1` | el envoltorio; también se puede usar a mano: `run-safe.ps1 -TimeoutSec 120 -IdleSec 60 "npm test"` |
| `install.ps1` | instala / actualiza / desinstala |
| `hooks.template.json` | entrada que se fusiona en `~/.gemini/config/hooks.json` |
| `terminal-execution.md` | regla siempre activa para los agentes (se instala en `~/.gemini/config/rules/`) |
| `token-budget.md` | regla siempre activa: leer por rangos, editar en su lugar, no imprimir datos (se instala junto a la anterior) |
| `agents/coder.template.md` | plantilla de los 7 subagentes (obsoletos; solo con `-WithCustomAgents`) |
| `agents/make_agents.py` | genera `agents/coder-*/agent.md` a partir de la plantilla |
| `templates/AGENTS.md`, `templates/.agent-guard.json` | plantillas para nuevos repos |
| `test_guard.py` | pruebas de la lógica del guard |
| `e2e_guard.py` | prueba de ejecución real en la máquina |
| `logs/guard.log` | una línea JSON por decisión (no versionado) |
| `guard.config.json` | configuración global de la máquina (no versionado) |

## Limitaciones conocidas

- Solo Windows (el envoltorio es PowerShell).
- Los subagentes creados con `define_subagent` siguen sin protección: trabaja con un solo agente
  (§0.1).
- `view_file` y `write_to_file` no pasan por el hook en la versión actual de Antigravity (§2).
- Las cifras de la §1 son de una máquina y una versión de Antigravity concretas; si una actualización
  cambia el sandbox, vuelve a medir antes de cambiar `bypass_sandbox`.
