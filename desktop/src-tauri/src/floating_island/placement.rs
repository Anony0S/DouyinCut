//! Positions are physical desktop pixels. The saved point belongs to the
//! collapsed capsule, independent of the surrounding transparent WebView.
use super::{WebviewWindow, WINDOW_LOGICAL_HEIGHT, WINDOW_LOGICAL_WIDTH};
use serde::Serialize;

const INSET: f64 = 8.0;
const HEIGHT: f64 = 28.0;
const MARGIN: f64 = 10.0;
const SNAP: f64 = 22.0;

pub(super) type Point = (i32, i32);

#[derive(Clone, Copy, Debug, Default, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Layout {
    pub anchor_x: f64,
    pub anchor_y: f64,
    pub upward: bool,
    pub room: f64,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) struct Placement {
    pub point: Point,
    pub origin: Point,
    pub layout: Layout,
    pub screen: Screen,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Rect {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
}

impl Rect {
    fn contains(self, (x, y): Point) -> bool {
        (self.left..self.right).contains(&x) && (self.top..self.bottom).contains(&y)
    }

    fn overlap(self, other: Self) -> i64 {
        let w = self.right.min(other.right) - self.left.max(other.left);
        let h = self.bottom.min(other.bottom) - self.top.max(other.top);
        i64::from(w.max(0)) * i64::from(h.max(0))
    }

    fn covers(self, screen: Self) -> bool {
        self.left <= screen.left + 1
            && self.top <= screen.top + 1
            && self.right >= screen.right - 1
            && self.bottom >= screen.bottom - 1
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) struct Screen {
    bounds: Rect,
    work: Rect,
    pub scale: f64,
}

impl Screen {
    pub fn contains(self, p: Point) -> bool {
        self.bounds.contains(p)
    }

    fn px(self, logical: f64) -> i32 {
        (logical * self.scale).round() as i32
    }

    fn default_point(self) -> Point {
        let area = self.work;
        ((area.left + area.right) / 2, area.top + self.px(MARGIN))
    }

    // Preserve edge offsets and the relative position inside the usable area
    // when switching screens, including displays to the left of the primary.
    fn map_point(self, (x, y): Point, to: Screen) -> Point {
        if self == to {
            return (x, y);
        }
        let a = self.work;
        let b = to.work;
        let project = |v: i32, min: i32, max: i32, low: i32, high: i32| {
            let ratio = f64::from(v - min) / f64::from((max - min).max(1));
            low + (f64::from(high - low) * ratio.clamp(0.0, 1.0)).round() as i32
        };
        let start = self.px(MARGIN);
        let end = self.px(MARGIN + HEIGHT);
        let next_start = to.px(MARGIN);
        let next_end = to.px(MARGIN + HEIGHT);
        (
            project(
                x,
                a.left + start,
                a.right - start,
                b.left + next_start,
                b.right - next_start,
            ),
            project(
                y,
                a.top + start,
                a.bottom - end,
                b.top + next_start,
                b.bottom - next_end,
            ),
        )
    }

    pub fn place(self, (x, y): Point, snap_width: Option<f64>) -> Placement {
        let area = self.work;
        let margin = self.px(MARGIN);
        let left = area.left + margin;
        let right = (area.right - margin).max(left);
        let top = area.top + margin;
        let bottom = (area.bottom - self.px(MARGIN + HEIGHT)).max(top);
        let constrain = |v: i32, min: i32, max: i32, radius: i32| {
            if snap_width.is_some() && v - min <= radius && v - min < max - v {
                min
            } else if snap_width.is_some() && max - v <= radius {
                max
            } else {
                v.clamp(min, max)
            }
        };
        let x = constrain(
            x,
            left,
            right,
            self.px(SNAP + snap_width.unwrap_or(0.0) / 2.0),
        );
        let y = constrain(y, top, bottom, self.px(SNAP));
        let upward = y - top > bottom - y;
        let w = self.px(WINDOW_LOGICAL_WIDTH);
        let h = self.px(WINDOW_LOGICAL_HEIGHT);
        let wx = (x - w / 2).clamp(area.left, (area.right - w).max(area.left));
        // Keep the WebView stationary through the middle of the screen.
        // Reversing the panel must not jump the native window by its height.
        let wy = ((area.top + area.bottom - h) / 2)
            .clamp(y + self.px(HEIGHT + INSET) - h, y - self.px(INSET));
        let room = if upward {
            y + self.px(HEIGHT) - area.top.max(wy)
        } else {
            area.bottom.min(wy + h) - y
        };
        Placement {
            point: (x, y),
            origin: (wx, wy),
            screen: self,
            layout: Layout {
                anchor_x: f64::from(x - wx) / self.scale,
                anchor_y: f64::from(y - wy) / self.scale,
                upward,
                room: f64::from(room) / self.scale - MARGIN,
            },
        }
    }
}

pub(super) fn screens(window: &WebviewWindow) -> Vec<Screen> {
    let mut screens: Vec<_> = window
        .available_monitors()
        .unwrap_or_default()
        .into_iter()
        .map(|m| {
            let rect = |p: &tauri::PhysicalPosition<i32>, s: &tauri::PhysicalSize<u32>| Rect {
                left: p.x,
                top: p.y,
                right: p.x + s.width as i32,
                bottom: p.y + s.height as i32,
            };
            Screen {
                bounds: rect(m.position(), m.size()),
                work: rect(&m.work_area().position, &m.work_area().size),
                scale: m.scale_factor(),
            }
        })
        .collect();
    screens.sort_by_key(|m| !m.contains((0, 0)));
    screens
}

#[derive(Clone, Copy)]
struct Foreground {
    rect: Rect,
    maximized: bool,
}

#[cfg(windows)]
fn foreground() -> Option<Foreground> {
    use windows_sys::Win32::{
        Foundation::RECT,
        UI::WindowsAndMessaging::{
            GetClassNameW, GetForegroundWindow, GetWindowLongPtrW, GetWindowRect, IsIconic,
            IsZoomed, GWL_STYLE, WS_CAPTION,
        },
    };
    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.is_null() || IsIconic(hwnd) != 0 {
            return None;
        }
        let mut name = [0u16; 64];
        let len = GetClassNameW(hwnd, name.as_mut_ptr(), name.len() as i32);
        if matches!(
            String::from_utf16_lossy(&name[..len as usize]).as_str(),
            "Progman" | "WorkerW" | "Shell_TrayWnd" | "Shell_SecondaryTrayWnd"
        ) {
            return None;
        }
        let mut r: RECT = std::mem::zeroed();
        if GetWindowRect(hwnd, &mut r) == 0 || r.left >= r.right || r.top >= r.bottom {
            return None;
        }
        let style = GetWindowLongPtrW(hwnd, GWL_STYLE) as u32;
        Some(Foreground {
            rect: Rect {
                left: r.left,
                top: r.top,
                right: r.right,
                bottom: r.bottom,
            },
            maximized: IsZoomed(hwnd) != 0 && style & WS_CAPTION == WS_CAPTION,
        })
    }
}

#[cfg(not(windows))]
fn foreground() -> Option<Foreground> {
    None
}

#[derive(Default)]
pub(super) struct Tracking {
    last_active: Option<Screen>,
    manual: bool,
}

impl Tracking {
    pub fn moved(&mut self) {
        self.manual = true;
    }

    pub fn locate(
        &mut self,
        monitors: &[Screen],
        saved: Option<Point>,
        follow: bool,
    ) -> Option<(Placement, bool)> {
        self.resolve(monitors, saved, follow, foreground())
    }

    fn resolve(
        &mut self,
        monitors: &[Screen],
        saved: Option<Point>,
        follow: bool,
        fg: Option<Foreground>,
    ) -> Option<(Placement, bool)> {
        let primary = *monitors.first()?;
        let active = fg.and_then(|f| {
            monitors
                .iter()
                .copied()
                .filter(|m| m.bounds.overlap(f.rect) > 0)
                .max_by_key(|m| m.bounds.overlap(f.rect))
        });
        if let Some(screen) = active {
            if self.last_active.is_some_and(|last| last != screen) {
                self.manual = false;
            }
            self.last_active = Some(screen);
        }
        let source = saved.and_then(|p| {
            monitors
                .iter()
                .copied()
                .find(|m| m.contains(p))
                .map(|m| (m, p))
        });
        let pinned = source.map(|(m, _)| m).unwrap_or(primary);
        let target = if follow && !self.manual {
            self.last_active
                .filter(|m| monitors.contains(m))
                .unwrap_or(pinned)
        } else {
            pinned
        };
        let point = source
            .map(|(m, p)| m.map_point(p, target))
            .unwrap_or_else(|| target.default_point());
        let fullscreen = fg.is_some_and(|f| !f.maximized && f.rect.covers(target.bounds));
        Some((target.place(point, None), fullscreen))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const PRIMARY: Screen = Screen {
        bounds: Rect {
            left: 0,
            top: 0,
            right: 1920,
            bottom: 1080,
        },
        work: Rect {
            left: 0,
            top: 0,
            right: 1920,
            bottom: 1032,
        },
        scale: 1.0,
    };
    const SECONDARY: Screen = Screen {
        bounds: Rect {
            left: -2560,
            top: -320,
            right: 0,
            bottom: 1120,
        },
        work: Rect {
            left: -2560,
            top: -320,
            right: 0,
            bottom: 1060,
        },
        scale: 1.5,
    };

    #[test]
    fn default_and_clamped_positions_stay_within_work_area() {
        let top = PRIMARY.place(PRIMARY.default_point(), None);
        assert_eq!(top.origin, ((1920 - 456) / 2, 2));
        assert!(!top.layout.upward);
        let low = PRIMARY.place((2500, 1400), None);
        assert_eq!(low.point, (1910, 994));
        assert!(low.layout.upward);
        assert_eq!(low.origin.1 + 580 - 8, 1032 - 10);
        let top_left = SECONDARY.place((-3000, -1200), None);
        assert_eq!(top_left.point, (-2545, -305));
        assert_eq!(top_left.layout.anchor_x, 10.0);
    }

    #[test]
    fn crossing_center_keeps_the_native_window_and_trigger_in_place() {
        for screen in [PRIMARY, SECONDARY] {
            let x = screen.default_point().0;
            let mid = (screen.work.top + screen.work.bottom - screen.px(HEIGHT)) / 2;
            let above = screen.place((x, mid - 1), None);
            let below = screen.place((x, mid + 1), None);
            assert_eq!(above.origin, below.origin);
            assert!(!above.layout.upward && below.layout.upward);
            for p in [above, below] {
                assert_eq!(p.origin.1 + screen.px(p.layout.anchor_y), p.point.1);
                assert!(p.layout.room >= 270.0);
            }
        }
    }

    #[test]
    fn snap_uses_visible_width_only_on_release() {
        assert_eq!(PRIMARY.place((100, 25), Some(152.0)).point, (10, 10));
        assert_eq!(PRIMARY.place((100, 25), None).point, (100, 25));
        assert_eq!(PRIMARY.place((110, 35), Some(152.0)).point, (110, 35));
        assert_eq!(PRIMARY.place((1770, 980), Some(290.0)).point, (1910, 994));
        assert_eq!(
            SECONDARY.place((-2420, -279), Some(152.0)).point,
            (-2545, -305)
        );
    }

    #[test]
    fn fullscreen_is_specific_to_display_and_excludes_maximized_windows() {
        let mut tracking = Tracking::default();
        let screens = [PRIMARY, SECONDARY];
        let saved = Some((1910, 994));
        let mut fg = Foreground {
            rect: SECONDARY.bounds,
            maximized: false,
        };
        let (pos, hide) = tracking.resolve(&screens, saved, true, Some(fg)).unwrap();
        assert_eq!(pos.point, (-15, 1003));
        assert!(hide);
        let (pos, hide) = tracking.resolve(&screens, saved, false, Some(fg)).unwrap();
        assert_eq!(pos.point, saved.unwrap());
        assert!(!hide);
        fg.maximized = true;
        assert!(!tracking.resolve(&screens, saved, true, Some(fg)).unwrap().1);
        fg.rect = SECONDARY.work;
        fg.maximized = false;
        assert!(!tracking.resolve(&screens, saved, true, Some(fg)).unwrap().1);
    }

    #[test]
    fn manual_move_holds_until_active_screen_changes_and_unplug_falls_back() {
        let screens = [PRIMARY, SECONDARY];
        let mut t = Tracking::default();
        let fg = |s: Screen| {
            Some(Foreground {
                rect: s.work,
                maximized: false,
            })
        };
        let saved = Some((-1280, -305));
        assert_eq!(
            t.resolve(&screens, saved, true, fg(PRIMARY))
                .unwrap()
                .0
                .point,
            (960, 10)
        );
        t.moved();
        assert_eq!(
            t.resolve(&screens, saved, true, fg(PRIMARY))
                .unwrap()
                .0
                .point,
            saved.unwrap()
        );
        t.resolve(&screens, saved, true, fg(SECONDARY));
        assert_eq!(
            t.resolve(&screens, saved, true, fg(PRIMARY))
                .unwrap()
                .0
                .point,
            (960, 10)
        );
        assert_eq!(
            t.resolve(&[PRIMARY], saved, false, None).unwrap().0.point,
            (960, 10)
        );
    }
}
