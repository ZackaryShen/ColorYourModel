//! Clip convex polygons in projector XY. Depth is carried along their affine edges.
use super::{cross, Point};

fn clip(polygon: &[Point], signed: impl Fn(Point) -> f64) -> Vec<Point> {
    let mut result = Vec::with_capacity(polygon.len() + 1);
    let Some(mut previous) = polygon.last().copied() else {
        return result;
    };
    let mut old_distance = signed(previous);
    for &point in polygon {
        let distance = signed(point);
        if (old_distance >= 0.) != (distance >= 0.) {
            result.push(previous + (point - previous) * (old_distance / (old_distance - distance)));
        }
        if distance >= 0. {
            result.push(point);
        }
        previous = point;
        old_distance = distance;
    }
    result
}

pub(super) fn clip_to_image(tri: [Point; 3]) -> Vec<Point> {
    let mut polygon = tri.to_vec();
    for (axis, bound, sign) in [(0, 0., 1.), (0, 1., -1.), (1, 0., 1.), (1, 1., -1.)] {
        polygon = clip(&polygon, |p| (p[axis] - bound) * sign);
    }
    polygon
}

/// Peel off convex pieces outside successive blocker half-planes. Only the
/// intersection of all three interiors has actually been proven hidden.
pub(super) fn subtract(
    mut polygon: Vec<Point>,
    blocker: [Point; 3],
    winding: f64,
    uncovered: &mut Vec<Vec<Point>>,
) {
    for i in 0..3 {
        let a = blocker[i];
        let edge = blocker[(i + 1) % 3] - a;
        let side = |p: Point| cross(edge, p - a) * winding;
        if polygon.iter().all(|&p| side(p) >= 0.) {
            continue;
        }
        if polygon.iter().all(|&p| side(p) <= 0.) {
            uncovered.push(polygon);
            return;
        }
        uncovered.push(clip(&polygon, |p| -side(p)));
        polygon = clip(&polygon, side);
    }
}
