# W<N>-Z: integración (corre SOLA después de W<N>-A … W<N>-D)

Lee `temp/<p>/ola-N/00-CONTRATOS.md`. Los secretos (`.env`) nunca se imprimen ni se copian.

**Propiedad:** solo correcciones en archivos de A-D (y scripts de `package.json`). Si un arreglo
cambia un contrato, detente y di qué archivo y por qué.

1. Instalar si cambió `package.json`; suite completa, typecheck, build: corregir hasta que pasen.
2. Arrancar con el script del repo y correr el check externo del proyecto (conformance, e2e, etc.):
   nada en FAIL.
3. Flujo principal de punta a punta (si usa un modelo real: máximo N corridas; corregir
   instrucciones/prompts antes que código cuando el problema sea de comportamiento).
4. Borrar lo que se haya creado para probar; parar lo que se haya arrancado.

**Pruebas:** puntos 1-3.
