#include "shape.hpp"

namespace geometry {

int Shape::sides() const {
    return 0;
}

Circle::Circle(double radius) : radius_(radius) {}

double Circle::area() const {
    return 3.14159 * radius_ * radius_;
}

int Circle::sides() const {
    return 0;
}

Rectangle::Rectangle(double width, double height)
    : width_(width), height_(height) {}

double Rectangle::area() const {
    return width_ * height_;
}

int Rectangle::sides() const {
    return 4;
}

}  // namespace geometry
