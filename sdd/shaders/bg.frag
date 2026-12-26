#version 440
#include "frame.glsl"

layout(location = 0) in vec2 v_dev;
layout(location = 0) out vec4 fragColor;

void main() {
    vec4 c = bg;
    if (gridp.z > 0.5) {
        vec2 scene = (v_dev - camera.yz) / camera.x;
        vec2 nearest = floor(scene / gridp.x + 0.5) * gridp.x;
        float d = length((scene - nearest) * camera.x);
        float cov = clamp(gridp.y + 0.5 - d, 0.0, 1.0);
        c = grid * cov + c * (1.0 - grid.a * cov);
    }
    fragColor = c * viewport.w;
}
