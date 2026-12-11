package com.shop.web;

import java.math.BigDecimal;
import java.util.List;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

import com.shop.model.Order;
import com.shop.service.OrderService;

@RestController
public class OrderController {
    private final OrderService orderService;

    public OrderController(OrderService orderService) {
        this.orderService = orderService;
    }

    @GetMapping("/revenue")
    public BigDecimal revenue(List<Order> orders) {
        return orderService.computeRevenue(orders);
    }
}
