-- Demo mart (added by lineage-copilot): monthly KPIs for the board deck.
with daily as (

    select * from {{ ref('revenue_daily') }}

),

monthly as (

    select
        date_trunc('month', order_date) as revenue_month,
        sum(order_count) as order_count,
        sum(total_revenue) as revenue,
        sum(total_revenue - returned_revenue) as net_revenue,
        sum(coupon_revenue) / nullif(sum(total_revenue), 0) as coupon_share

    from daily

    group by 1

)

select * from monthly
