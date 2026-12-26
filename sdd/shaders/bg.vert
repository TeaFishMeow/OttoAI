#version 440
// 整屏一个三角形：底色 + 网格点在片元里按相机算，不再有网格贴图，缩放时也不用重建。
#include "frame.glsl"

layout(location = 0) out vec2 v_dev;

void main() {
    vec2 ndc = vec2(float((gl_VertexIndex << 1) & 2) * 2.0 - 1.0, float(gl_VertexIndex & 2) * 2.0 - 1.0);
    gl_Position = vec4(ndc, 0.0, 1.0);
    // 用插值出的设备像素坐标，不用 gl_FragCoord：各后端的原点不同
    v_dev = vec2((ndc.x + 1.0) * 0.5 * viewport.x, (1.0 - ndc.y * viewport.z) * 0.5 * viewport.y);
}
