#version 440
// 底板与 canvas._surface 一一对应：投影四层 → 光晕 → 底色 → 顶部高光 → 描边。
// 形态过渡、悬停浮起、拿起放下每帧只改实例参数，不再在 CPU 上重画、重新上传。

layout(location = 0) in vec2 v_pos;
layout(location = 1) in vec2 v_uv;
layout(location = 2) flat in vec4 v_rect;
layout(location = 3) flat in vec4 v_clip;
layout(location = 4) flat in vec4 v_clipx;
layout(location = 5) flat in vec4 v_fill;
layout(location = 6) flat in vec4 v_stroke;
layout(location = 7) flat in vec4 v_halo;
layout(location = 8) flat in vec4 v_shape;
layout(location = 9) flat in vec4 v_misc;

layout(location = 0) out vec4 fragColor;
layout(binding = 1) uniform sampler2D tex;

float rrect(vec2 p, vec4 r, float rad) {
    vec2 h = r.zw * 0.5;
    rad = clamp(rad, 0.0, min(h.x, h.y));
    vec2 q = abs(p - (r.xy + h)) - (h - rad);
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - rad;
}

float cover(float d, float px) {
    return clamp(0.5 - d / px, 0.0, 1.0);
}

vec4 over(vec4 src, vec4 dst) {
    return src + dst * (1.0 - src.a);
}

vec4 surface(vec2 p, float px) {
    float w = v_rect.z, h = v_rect.w;
    float radius = v_shape.y, ew = v_shape.z, k = v_shape.w;
    vec4 c = vec4(0.0);
    if (k > 0.0) {
        vec3 layers[4] = vec3[4](vec3(1.0, 1.0, 34.0), vec3(3.0, 3.0, 20.0), vec3(6.0, 6.0, 11.0),
                                 vec3(10.0, 10.0, 5.0));
        for (int i = 0; i < 4; ++i) {
            float g = layers[i].x, dy = layers[i].y;
            float a = min(255.0, floor(layers[i].z * k)) / 255.0;
            vec4 r = vec4(-g * 0.6, -g * 0.2 + dy * 0.5, w + g * 1.2, h + g * 0.8);
            c = over(vec4(0.0, 0.0, 0.0, a) * cover(rrect(p, r, radius + g * 0.6), px), c);
        }
    }
    if (v_halo.a > 0.0) {
        float d = rrect(p, vec4(-1.5, -1.5, w + 3.0, h + 3.0), radius + 1.5);
        c = over(v_halo * cover(abs(d) - 2.5, px), c);
    }
    float body = rrect(p, vec4(0.0, 0.0, w, h), radius);
    c = over(v_fill * cover(body, px), c);
    if (v_misc.w > 0.5) {
        float line = cover(abs(p.y - 0.5) - 0.5, px);
        // QPen 默认方头：线两端各多出半个线宽
        float span = clamp(min(p.x - radius + 0.5, w - radius + 0.5 - p.x) / px + 0.5, 0.0, 1.0);
        c = over(vec4(14.0 / 255.0) * (line * span * cover(body, px)), c);
    }
    if (ew > 0.0) {
        float d = rrect(p, vec4(ew * 0.5, ew * 0.5, w - ew, h - ew), radius);
        c = over(v_stroke * cover(abs(d) - ew * 0.5, px), c);
    }
    return c;
}

void main() {
    float px = v_misc.y;
    vec4 c;
    if (v_shape.x > 0.5) {
        c = surface(v_pos - v_rect.xy, px);
    } else {
        c = texture(tex, v_uv);
        if (v_clip.z > 0.0) {
            float cov = cover(rrect(v_pos, v_clip, v_misc.z), px);
            if (v_clipx.z > 0.0)
                cov = max(cov, cover(rrect(v_pos, v_clipx, 0.0), px));
            c *= cov;
        }
    }
    fragColor = c * v_misc.x;
}
