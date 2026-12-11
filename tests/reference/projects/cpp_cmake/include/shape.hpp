#ifndef SHAPES_SHAPE_HPP
#define SHAPES_SHAPE_HPP

namespace geometry {

class Shape {
public:
    virtual ~Shape() = default;
    virtual double area() const = 0;
    virtual int sides() const;
};

class Circle : public Shape {
public:
    explicit Circle(double radius);
    double area() const override;
    int sides() const override;

private:
    double radius_;
};

class Rectangle : public Shape {
public:
    Rectangle(double width, double height);
    double area() const override;
    int sides() const override;

private:
    double width_;
    double height_;
};

}  // namespace geometry

#endif
