#version 440
// 一个实例 = 连线里的一段三次曲线（直线、圆角拐弯都换算成三次曲线）。曲线在这里细分成 SEGS 段的三角带，
// 宽度按当前缩放换算：平移、缩放时连线不用重新计算；拖动节点只改相连那几段的四个控制点。
#include "frame.glsl"

layout(location = 0) in vec4 p01;    // 起点、第一个控制点（场景单位）
layout(location = 1) in vec4 p23;    // 第二个控制点、终点
layout(location = 2) in vec4 style;  // 半线宽（场景单位）, 虚线实段长（0 = 实线）, 虚线周期, 这一段起点的弧长
layout(location = 3) in vec4 color;  // 预乘

layout(location = 0) out float v_dist;
layout(location = 1) out float v_along;
layout(location = 2) flat out vec4 v_color;
layout(location = 3) flat out vec4 v_line;   // 半线宽（设备像素）, 细线淡化, 实段长, 周期（都按设备像素）

const int SEGS = 24;

vec2 bez(float t) {
    float u = 1.0 - t;
    return u * u * u * p01.xy + 3.0 * u * u * t * p01.zw + 3.0 * u * t * t * p23.xy + t * t * t * p23.zw;
}

vec2 dbez(float t) {
    float u = 1.0 - t;
    return 3.0 * u * u * (p01.zw - p01.xy) + 6.0 * u * t * (p23.xy - p01.zw) + 3.0 * t * t * (p23.zw - p23.xy);
}

// 0..t 的弧长：五点高斯积分（虚线在拐弯处也等距）
float arclen(float t) {
    float x[5] = float[5](-0.9061798459, -0.5384693101, 0.0, 0.5384693101, 0.9061798459);
    float w[5] = float[5](0.2369268851, 0.4786286705, 0.5688888889, 0.4786286705, 0.2369268851);
    float sum = 0.0;
    for (int i = 0; i < 5; ++i)
        sum += w[i] * length(dbez(0.5 * t * (x[i] + 1.0)));
    return 0.5 * t * sum;
}

void main() {
    int seg = gl_VertexIndex >> 1;
    float side = (gl_VertexIndex & 1) == 0 ? -1.0 : 1.0;
    float t = float(seg) / float(SEGS);
    vec2 p = bez(t);
    vec2 d = dbez(t);
    if (dot(d, d) < 1e-10)
        d = p23.zw - p01.xy;
    if (dot(d, d) < 1e-10)
        d = vec2(1.0, 0.0);
    vec2 n = normalize(vec2(-d.y, d.x));
    float s = camera.x;
    float hw = style.x * s;
    float hwv = max(hw, 0.5);
    float ext = hwv + 1.0;
    gl_Position = to_ndc(p * s + camera.yz + n * (side * ext));
    v_dist = side * ext;
    v_along = (style.w + arclen(t)) * s;
    v_color = color * viewport.w;
    v_line = vec4(hwv, clamp(hw * 2.0, 0.0, 1.0), style.y * s, style.z * s);
}
