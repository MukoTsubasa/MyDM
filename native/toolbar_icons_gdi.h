#pragma once

// Native equivalent of the live 48x48 glyphs in app/toolbar_icons.py and
// app/pillow_icons.py. Adapted from the user-supplied standalone Win32 sample;
// this header has no commands, state, downloads, or window procedure.
#include <windows.h>
#include <gdiplus.h>
#include <cmath>

namespace toolbar_icons_gdi {
enum class Glyph {
    add, resume, stop, stop_all, remove, clear_done, options, scheduler,
    start_queue, stop_queue, grabber, friend_icon
};

struct Runtime {
    ULONG_PTR token = 0;
    Runtime() {
        Gdiplus::GdiplusStartupInput input{};
        Gdiplus::GdiplusStartup(&token, &input, nullptr);
    }
    ~Runtime() {
        if (token) Gdiplus::GdiplusShutdown(token);
    }
};

inline bool ready() {
    static Runtime runtime;
    return runtime.token != 0;
}

inline COLORREF ink_for(Glyph glyph, bool dark) {
    // app/theme.py ICON_COLORS, in TOOLBAR_ACTIONS order.
    constexpr COLORREF dark_inks[] = {
        RGB(0x69, 0xc9, 0x77), RGB(0x4a, 0x9a, 0xd6),
        RGB(0x9c, 0xa4, 0xaf), RGB(0x9c, 0xa4, 0xaf),
        RGB(0xdc, 0x6b, 0x72), RGB(0xdc, 0x6b, 0x72),
        RGB(0xaa, 0x91, 0xcb), RGB(0xd9, 0xac, 0x48),
        RGB(0x5c, 0xaa, 0xcc), RGB(0x5c, 0xaa, 0xcc),
        RGB(0xb8, 0x96, 0xca), RGB(0xd2, 0x90, 0xae)
    };
    constexpr COLORREF light_inks[] = {
        RGB(0x2e, 0x8b, 0x57), RGB(0x23, 0x74, 0xb8),
        RGB(0x63, 0x6b, 0x75), RGB(0x63, 0x6b, 0x75),
        RGB(0xc4, 0x45, 0x4d), RGB(0xc4, 0x45, 0x4d),
        RGB(0x7a, 0x5c, 0xa3), RGB(0xb5, 0x83, 0x1d),
        RGB(0x2f, 0x7f, 0xa3), RGB(0x2f, 0x7f, 0xa3),
        RGB(0x8a, 0x5e, 0xa3), RGB(0xb8, 0x5c, 0x86)
    };
    return (dark ? dark_inks : light_inks)[static_cast<int>(glyph)];
}

inline void draw(HDC dc, const RECT& rect, Glyph glyph, COLORREF ink_ref,
                 COLORREF backdrop_ref) {
    if (!dc || !ready()) return;
    Gdiplus::Graphics graphics(dc);
    graphics.SetSmoothingMode(Gdiplus::SmoothingModeHighQuality);
    graphics.SetPixelOffsetMode(Gdiplus::PixelOffsetModeHighQuality);
    graphics.TranslateTransform(static_cast<float>(rect.left),
                                static_cast<float>(rect.top));
    graphics.ScaleTransform(float(rect.right - rect.left) / 48.0f,
                            float(rect.bottom - rect.top) / 48.0f);
    Gdiplus::Color ink(255, GetRValue(ink_ref), GetGValue(ink_ref),
                       GetBValue(ink_ref));
    Gdiplus::Color tint(41, GetRValue(ink_ref), GetGValue(ink_ref),
                        GetBValue(ink_ref));
    Gdiplus::Color strong(225, GetRValue(ink_ref), GetGValue(ink_ref),
                          GetBValue(ink_ref));
    Gdiplus::Color backdrop(255, GetRValue(backdrop_ref),
                            GetGValue(backdrop_ref), GetBValue(backdrop_ref));
    Gdiplus::Pen pen(ink, 2.4f);
    pen.SetStartCap(Gdiplus::LineCapRound);
    pen.SetEndCap(Gdiplus::LineCapRound);
    pen.SetLineJoin(Gdiplus::LineJoinRound);
    Gdiplus::Pen thick(ink, 2.9f);
    thick.SetStartCap(Gdiplus::LineCapRound);
    thick.SetEndCap(Gdiplus::LineCapRound);
    Gdiplus::SolidBrush tint_brush(tint), strong_brush(strong);
    Gdiplus::SolidBrush backdrop_brush(backdrop);
    using Gdiplus::PointF;
    switch (glyph) {
        case Glyph::add:
        case Glyph::resume:
        case Glyph::stop: {
            graphics.FillEllipse(&tint_brush, 9, 9, 30, 30);
            graphics.DrawEllipse(&pen, 9, 9, 30, 30);
            if (glyph == Glyph::add) {
                graphics.DrawLine(&thick, 24, 16, 24, 32);
                graphics.DrawLine(&thick, 16, 24, 32, 24);
            } else if (glyph == Glyph::resume) {
                PointF tri[] = {{20.5f, 17}, {31.5f, 24}, {20.5f, 31}};
                graphics.FillPolygon(&strong_brush, tri, 3);
                graphics.DrawPolygon(&pen, tri, 3);
            } else {
                graphics.FillRectangle(&strong_brush, 18.5f, 18.5f, 11.0f, 11.0f);
                graphics.DrawRectangle(&pen, 18.5f, 18.5f, 11.0f, 11.0f);
            }
            break;
        }
        case Glyph::stop_all: {
            PointF hand[] = {
                {18,25},{18,12.5f},{21.6f,12.5f},{21.6f,23},
                {21.6f,10.5f},{25.2f,10.5f},{25.2f,22},
                {25.2f,12},{28.8f,12},{28.8f,24},
                {32.5f,21.8f},{34.5f,24.3f},{29,37},{19,37},
                {12.2f,27.5f},{14.8f,25.1f}
            };
            graphics.FillPolygon(&tint_brush, hand, 16);
            graphics.DrawPolygon(&pen, hand, 16);
            break;
        }
        case Glyph::remove:
        case Glyph::clear_done: {
            graphics.DrawLine(&pen, 13, 15, 35, 15);
            PointF lid[] = {{19.5f,15},{19.5f,11.5f},
                            {28.5f,11.5f},{28.5f,15}};
            graphics.DrawLines(&pen, lid, 4);
            PointF body[] = {{16,15},{32,15},{30.2f,38},{17.8f,38}};
            graphics.FillPolygon(&tint_brush, body, 4);
            graphics.DrawPolygon(&pen, body, 4);
            if (glyph == Glyph::remove) {
                graphics.DrawLine(&pen, 21.5f, 20.5f, 21.5f, 32.5f);
                graphics.DrawLine(&pen, 26.5f, 20.5f, 26.5f, 32.5f);
            } else {
                PointF check[] = {{19.5f,26.5f},{23,30},{29.5f,22}};
                graphics.DrawLines(&thick, check, 3);
            }
            break;
        }
        case Glyph::options: {
            for (int degrees = 0; degrees < 360; degrees += 45) {
                float radians = float(degrees) * 3.14159265f / 180.0f;
                graphics.DrawLine(&thick,
                    24 + 12.5f * std::cos(radians),
                    24 + 12.5f * std::sin(radians),
                    24 + 16 * std::cos(radians),
                    24 + 16 * std::sin(radians));
            }
            graphics.FillEllipse(&tint_brush, 12, 12, 24, 24);
            graphics.DrawEllipse(&pen, 12, 12, 24, 24);
            graphics.FillEllipse(&backdrop_brush, 19.2f, 19.2f, 9.6f, 9.6f);
            graphics.DrawEllipse(&pen, 19.2f, 19.2f, 9.6f, 9.6f);
            break;
        }
        case Glyph::scheduler: {
            graphics.FillEllipse(&tint_brush, 10.5f, 11.5f, 27.0f, 27.0f);
            graphics.DrawEllipse(&pen, 10.5f, 11.5f, 27.0f, 27.0f);
            PointF hands[] = {{24,17},{24,25},{29.5f,28.5f}};
            graphics.DrawLines(&pen, hands, 3);
            graphics.DrawLine(&pen, 9.5f, 14.5f, 17.0f, 9.0f);
            graphics.DrawLine(&pen, 38.5f, 14.5f, 31.0f, 9.0f);
            break;
        }
        case Glyph::start_queue:
        case Glyph::stop_queue: {
            graphics.FillRectangle(&tint_brush, 10.5f, 10.5f, 21.0f, 20.0f);
            graphics.DrawRectangle(&pen, 10.5f, 10.5f, 21.0f, 20.0f);
            graphics.FillRectangle(&backdrop_brush, 16.5f, 16.5f, 21.0f, 20.0f);
            graphics.FillRectangle(&tint_brush, 16.5f, 16.5f, 21.0f, 20.0f);
            graphics.DrawRectangle(&pen, 16.5f, 16.5f, 21.0f, 20.0f);
            if (glyph == Glyph::start_queue) {
                PointF tri[] = {{23.5f,21.5f},{31.5f,26.5f},{23.5f,31.5f}};
                graphics.FillPolygon(&strong_brush, tri, 3);
                graphics.DrawPolygon(&pen, tri, 3);
            } else {
                graphics.FillRectangle(&strong_brush, 22.5f, 22.5f, 9.0f, 9.0f);
                graphics.DrawRectangle(&pen, 22.5f, 22.5f, 9.0f, 9.0f);
            }
            break;
        }
        case Glyph::grabber:
            graphics.FillEllipse(&tint_brush, 9, 9, 26, 26);
            graphics.DrawEllipse(&pen, 9, 9, 26, 26);
            graphics.DrawEllipse(&pen, 16, 9, 12, 26);
            graphics.DrawLine(&pen, 9, 22, 35, 22);
            graphics.DrawLine(&thick, 31.5f, 31.5f, 39.5f, 39.5f);
            break;
        case Glyph::friend_icon: {
            Gdiplus::GraphicsPath heart;
            heart.AddArc(10.5f, 12.5f, 13.5f, 13.5f, 150, 210);
            heart.AddArc(24.0f, 12.5f, 13.5f, 13.5f, 180.0f, 210.0f);
            heart.AddLine(36.6f, 22.5f, 24.0f, 37.5f);
            heart.AddLine(24.0f, 37.5f, 11.4f, 22.5f);
            heart.CloseFigure();
            graphics.FillPath(&tint_brush, &heart);
            graphics.DrawPath(&pen, &heart);
            break;
        }
    }
}
} // namespace toolbar_icons_gdi
