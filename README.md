# RetroVault

Gestor y lanzador todo-en-uno con experiencia **modo consola** para **Ubuntu Linux x86_64**, optimizado específicamente para **Intel HD Graphics 4400 (Haswell)** con **OpenGL forzado** (sin Vulkan), soporte completo para **PlayStation 5 DualSense** (USB-C y Bluetooth) y arquitectura híbrida **RetroArch + Dolphin Standalone**.

## Instalación en Ubuntu Linux x86_64

```bash
chmod +x scripts/setup_ubuntu.sh
./scripts/setup_ubuntu.sh
```

## Ejecución y pruebas

```bash
# Ejecutar suite completa de pruebas automatizadas
.venv/bin/pytest -v

# Iniciar RetroVault
.venv/bin/python -m retrovault
```

## Controles DualSense / Teclado

| DualSense | Teclado | Acción |
|---|---|---|
| Cruceta / Stick Izquierdo | Flechas | Navegar consolas, cuadrícula y panel |
| **✕ (Cruz)** | `Enter` | Jugar / Descargar y Jugar |
| **○ (Círculo)** | `Esc` | Atrás / Cancelar descarga / Cerrar modal |
| **L1 / R1** | `[` / `]` o `RePág` / `AvPág` | Cambiar de consola (o pestaña en Ajustes) |
| **△ (Triángulo)** | `F` | Añadir / quitar Favorito |
| **□ (Cuadrado)** | `/` o `Ctrl+F` | Alternar filtro / Buscar (FTS5) |
| **OPTIONS** | `Ctrl+,` o `F10` | Ajustes, Fuentes y Salud del Sistema |
| **L3 + R3** o **Botón PS** | — | Menú Rápido de RetroArch (Save States y Salir) |
| **Create + Options** | — | Salir de Dolphin directo a RetroVault |
