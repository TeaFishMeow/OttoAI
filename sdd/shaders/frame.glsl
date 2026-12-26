// 每帧只更新这一块（80 字节）。平移 / 缩放 / 淡入淡出都只改这里，节点和连线的顶点数据不动。
layout(std140, binding = 0) uniform Frame {
    vec4 camera;    // x：每个场景单位多少设备像素；y, z：场景原点的设备像素位置
    vec4 viewport;  // x, y：目标的像素尺寸；z：NDC 的 y 方向（+1 朝上，Vulkan 为 -1）；w：整帧不透明度
    vec4 bg;        // 背景色（预乘）
    vec4 grid;      // 网格点颜色（预乘）
    vec4 gridp;     // x：格距（场景单位）；y：点半径（设备像素）；z：是否画网格；w：保留
};

vec4 to_ndc(vec2 dev) {
    return vec4(dev.x / viewport.x * 2.0 - 1.0, viewport.z * (1.0 - dev.y / viewport.y * 2.0), 0.0, 1.0);
}
