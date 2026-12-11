package com.shop.model

import java.math.BigDecimal

import jakarta.persistence.Entity
import jakarta.persistence.Id
import jakarta.persistence.JoinColumn
import jakarta.persistence.ManyToOne
import jakarta.persistence.Table

@Entity
@Table(name = "orders")
class Order(
    @Id
    val id: Long,

    val total: BigDecimal,

    @ManyToOne
    @JoinColumn(name = "user_id")
    val user: User,
)
