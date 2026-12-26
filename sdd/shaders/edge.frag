#version 440

layout(location = 0) in float v_dist;
layout(location = 1) in float v_along;
layout(location = 2) flat in vec4 v_color;
layout(location = 3) flat in vec4 v_line;

layout(location = 0) out vec4 fragColor;

void main() {
    float cov = clamp(v_line.x + 0.5 - abs(v_dist), 0.0, 1.0) * v_line.y;
    if (v_line.z > 0.0) {
        float a = mod(v_along, v_line.w);
        cov *= clamp(a + 0.5, 0.0, 1.0) * clamp(v_line.z - a + 0.5, 0.0, 1.0);
    }
    fragColor = v_color * cov;
}
