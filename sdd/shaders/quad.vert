#version 440
// 一个实例 = 一块矩形：节点的底板（圆角、描边、投影、光晕全在片元里算）或一张贴图（卡片内容、浮层）。
// 四个顶点由 gl_VertexIndex 生成（三角带 0,1,2,3），不需要顶点缓冲。
#include "frame.glsl"

layout(location = 0) in vec4 rect;    // x, y, w, h：场景单位（space = 0）或设备像素（space = 1）
layout(location = 1) in vec4 uv;      // 贴图：u0, v0, u1, v1
layout(location = 2) in vec4 clip;    // 贴图的圆角裁剪框（同一坐标系），w <= 0 表示不裁
layout(location = 3) in vec4 clipx;   // 并入裁剪的一块直角矩形（工具条、挂点那一条），w <= 0 表示没有
layout(location = 4) in vec4 fill;    // 底板：底色（预乘）
layout(location = 5) in vec4 stroke;  // 底板：描边色（预乘）
layout(location = 6) in vec4 halo;    // 底板：选中光晕色（预乘），a = 0 表示没有
layout(location = 7) in vec4 shape;   // kind（0 贴图 / 1 底板）, 圆角, 描边宽, 投影强度
layout(location = 8) in vec4 misc;    // 不透明度, space, 对齐时的贴图像素宽, 高（0 = 不对齐）
layout(location = 9) in vec4 misc2;   // 裁剪圆角, 顶部高光（0 / 1）, 保留, 保留

layout(location = 0) out vec2 v_pos;
layout(location = 1) out vec2 v_uv;
layout(location = 2) flat out vec4 v_rect;
layout(location = 3) flat out vec4 v_clip;
layout(location = 4) flat out vec4 v_clipx;
layout(location = 5) flat out vec4 v_fill;
layout(location = 6) flat out vec4 v_stroke;
layout(location = 7) flat out vec4 v_halo;
layout(location = 8) flat out vec4 v_shape;
layout(location = 9) flat out vec4 v_misc;   // 不透明度 × 整帧, 每设备像素多少单位, 裁剪圆角, 高光

// 投影最外一层比底板大 6 个单位、往下 11 个单位；光晕 4 个单位。
const float PAD = 12.0;

void main() {
    vec2 corner = vec2(float(gl_VertexIndex & 1), float((gl_VertexIndex >> 1) & 1));
    float pad = shape.x > 0.5 ? PAD : 0.0;
    vec2 local = -vec2(pad) + corner * (rect.zw + 2.0 * pad);
    vec2 pos = rect.xy + local;
    float s = misc.y > 0.5 ? 1.0 : camera.x;
    vec2 t = misc.y > 0.5 ? vec2(0.0) : camera.yz;
    vec2 dev = pos * s + t;
    if (misc.z > 0.0) {
        // 静止时贴图按整数设备像素摆放、一比一取样：文字和静止前一样锐利
        vec2 origin = floor(rect.xy * s + t + 0.5);
        dev = origin + corner * misc.zw;
        pos = (dev - t) / s;
    }
    gl_Position = to_ndc(dev);
    v_pos = pos;
    v_uv = mix(uv.xy, uv.zw, corner);
    v_rect = rect;
    v_clip = clip;
    v_clipx = clipx;
    v_fill = fill;
    v_stroke = stroke;
    v_halo = halo;
    v_shape = shape;
    v_misc = vec4(misc.x * viewport.w, 1.0 / s, misc2.x, misc2.y);
}
