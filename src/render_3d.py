"""Render one model with the optional F3D Python bindings in a child process."""

from pathlib import Path
import sys

F3D_REQUIREMENT = 'f3d>=4'
F3D_MISSING_EXIT = 3


def render_model(source, output):
    import f3d

    f3d.Engine.autoload_plugins()
    engine = f3d.Engine.create(True)
    window = engine.window
    window.size = (1000, 750)
    engine.scene.add(source)
    camera = window.camera
    camera.reset_to_bounds()
    camera.azimuth(30)
    camera.elevation(20)
    camera.reset_to_bounds()
    window.render_to_image().save(output)


if __name__ == '__main__':
    source, output = map(Path, sys.argv[1:])
    try:
        render_model(source, output)
    except Exception as error:
        if isinstance(error, ModuleNotFoundError) and error.name == 'f3d':
            sys.exit(F3D_MISSING_EXIT)
        output.with_suffix('.txt').write_text(str(error), encoding='utf-8')
        sys.exit(1)
