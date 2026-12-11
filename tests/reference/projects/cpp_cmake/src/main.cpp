#include <iostream>
#include "shape.hpp"

namespace app {

double totalArea(const geometry::Shape& a, const geometry::Shape& b) {
    return a.area() + b.area();
}

}  // namespace app

int main() {
    geometry::Circle circle(2.0);
    geometry::Rectangle rect(3.0, 4.0);
    std::cout << app::totalArea(circle, rect) << std::endl;
    return 0;
}
